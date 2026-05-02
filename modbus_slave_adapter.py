"""
Модуль modbus_slave_adapter.py — Modbus-ведомый (slave) для виртуального контроллера.

Назначение:
  - Принимать кадры Modbus RTU из очереди, эмулирующей физический канал.
  - Проверять CRC, сравнивать адрес устройства со своим slave_id.
  - Разбирать запросы:
      * 0x10 (запись нескольких holding‑регистров) – преобразовывать в MCUCommand
        и отправлять во внутреннюю очередь виртуального MCU.
      * 0x03 (чтение holding‑регистров) – формировать ответ из последней
        полученной телеметрии, упаковывая её в регистры.
  - Работать в отдельном потоке, циклически опрашивая очередь запросов.
  - Использовать минимальную задержку, чтобы не блокировать симуляцию.
"""

import queue
import struct
import threading
from typing import Optional

from datatypes import (
    MCUCommand, MCUTelemetry, BreakInMode, BreakInState,
    DynoMotorMode, CriticalLimits, SensorFaultType
)
from modbus_utils import (
    parse_response_frame, build_request_frame,
    pack_float32, unpack_float32, calc_crc16
)


class ModbusSlaveAdapter:
    """
    Реализует поведение Modbus RTU slave-устройства.

    Атрибуты:
        slave           – адрес устройства (1..247).
        req_queue       – очередь входящих кадров от мастера.
        resp_queue      – очередь для отправки ответов мастеру.
        mc_cmd_queue    – очередь, в которую помещаются разобранные команды
                          для виртуального MCU.
    """

    def __init__(self,
                 req_queue: queue.Queue,
                 resp_queue: queue.Queue,
                 mc_cmd_queue: queue.Queue,
                 slave_addr: int = 1):
        self.req_queue = req_queue
        self.resp_queue = resp_queue
        self.mc_cmd_queue = mc_cmd_queue
        self.slave = slave_addr

        # Последняя полученная телеметрия (обновляется извне)
        self._current_telemetry: Optional[MCUTelemetry] = None
        self._telem_lock = threading.Lock()

        # Флаг для завершения потока
        self._running = True

    # ---------------------------------------------------------------
    # Установка телеметрии (вызывается из виртуального MCU)
    # ---------------------------------------------------------------
    def update_telemetry(self, tele: MCUTelemetry):
        """Сохраняет свежий снимок телеметрии для ответов на запросы 0x03."""
        with self._telem_lock:
            self._current_telemetry = tele

    # ---------------------------------------------------------------
    # Основной цикл ведомого
    # ---------------------------------------------------------------
    def run(self):
        """
        Запускается в отдельном потоке.
        Неблокирующе читает кадры из req_queue и обрабатывает их.
        """
        while self._running:
            try:
                # Ожидаем кадр с таймаутом 100 мс – чтобы поток мог завершиться
                frame = self.req_queue.get(timeout=0.1)
                self._process_frame(frame)
            except queue.Empty:
                continue

    def _process_frame(self, frame: bytes):
        """
        Разбирает принятый кадр Modbus.
        Если CRC верен и адрес совпадает, вызывает соответствующий обработчик.
        В случае ошибки (неверный CRC, неподдерживаемая функция и т.п.)
        кадр игнорируется – real Modbus slave должен возвращать исключение,
        но для упрощения мы не отвечаем.
        """
        try:
            addr, func, data = parse_response_frame(frame)
        except ValueError:
            # Ошибка CRC или слишком короткий кадр – молча отбрасываем
            return

        # Проверка адреса – реагируем только на свои запросы
        if addr != self.slave:
            return

        # Маршрутизация по коду функции
        if func == 0x10:   # Запись нескольких регистров
            self._handle_write_multiple_registers(data)
        elif func == 0x03:  # Чтение holding‑регистров
            self._handle_read_holding_registers(data)
        # остальные функции можно добавить при необходимости

    # ---------------------------------------------------------------
    # Обработчик записи регистров (0x10)
    # ---------------------------------------------------------------
    def _handle_write_multiple_registers(self, data: bytes):
        """
        Разбирает данные запроса 0x10, формирует MCUCommand
        и помещает её во внутреннюю очередь команд.
        Формат данных:
          [стартовый адрес (2 байта)] [кол-во регистров (2 байта)]
          [байт-счётчик (1 байт)] [значения (N*2 байт)]
        После обработки отправляет эхо-ответ (подтверждение) мастеру.
        """
        # Проверяем минимальную длину данных (2+2+1 = 5 байт)
        if len(data) < 5:
            return

        start_addr = struct.unpack('>H', data[0:2])[0]      # с ascii
        quantity = struct.unpack('>H', data[2:4])[
            0]      # количество регистров
        # сколько байт значений
        byte_count = data[4]
        regs_data = data[5:5+byte_count]                   # сами значения

        # Ожидаем команду в регистрах начиная с адреса 0
        if start_addr != 0 or quantity < 24:   # минимальный набор командных регистров
            return

        # Преобразование сырых регистров в MCUCommand
        cmd = self._registers_to_command(regs_data)

        # Отправляем команду виртуальному MCU (неблокирующе)
        try:
            self.mc_cmd_queue.put_nowait(cmd)
        except queue.Full:
            pass

        # Формируем эхо-ответ: копируем начало запроса (адрес, кол-во)
        response_data = struct.pack('>HH', start_addr, quantity)
        resp_frame = build_request_frame(self.slave, 0x10, response_data)
        self.resp_queue.put(resp_frame)

    def _registers_to_command(self, data: bytes) -> MCUCommand:
        """
        Преобразует массив регистров (data) в экземпляр MCUCommand.
        data – это байты значений регистров (каждый регистр = 2 байта, big‑endian).
        """
        def u16(reg_addr):
            """Читает 16-битное беззнаковое из data по индексу регистра."""
            return (data[reg_addr*2] << 8) | data[reg_addr*2+1]

        # Маппинг числового кода команды в строку
        cmd_id_map = {
            1: "start", 2: "stop", 3: "emergency_stop", 4: "next_stage",
            5: "reset_emergency", 6: "set_throttle", 7: "set_mode",
            8: "inject_fault", 9: "clear_fault"
        }
        command_id = cmd_id_map.get(u16(0), "")

        # Режим (BreakInMode)
        mode_val = u16(1)
        mode = BreakInMode(mode_val) if mode_val in [0, 1, 2] else None
        # Длительности (float32, занимают по 2 регистра)
        duration = unpack_float32(data, 2*2)       # регистр 2 -> байт 4
        warmup = unpack_float32(data, 4*2)         # регистр 4 -> байт 8
        target_rpm = unpack_float32(data, 6*2)     # регистр 6 -> байт 12
        target_torque = unpack_float32(data, 8*2)  # регистр 8 -> байт 16

        # Критические пределы (начиная с регистра 10)
        limits = CriticalLimits(
            max_engine_temp=unpack_float32(data, 10*2),
            min_oil_pressure=unpack_float32(data, 12*2),
            max_oil_pressure=unpack_float32(data, 14*2),
            min_fuel_pressure=unpack_float32(data, 16*2),
            max_fuel_pressure=unpack_float32(data, 18*2),
            max_boost_pressure=unpack_float32(data, 20*2),
            max_engine_rpm=unpack_float32(data, 22*2),
            max_dyno_motor_temp=unpack_float32(data, 24*2),
            max_resistor_temp=unpack_float32(data, 26*2)
        )

        throttle_raw = u16(28)          # 0..1000 → 0.0..100.0%
        manual_throttle = bool(u16(29))
        fault_idx = u16(30)
        fault_type_val = u16(31)

        # Собираем команду
        cmd = MCUCommand(
            command_id=command_id,
            slave_id=self.slave,
            mode=mode,
            duration_sec=duration if duration > 0 else None,
            warmup_duration_sec=warmup if warmup >= 0 else None,
            target_rpm=target_rpm,
            target_torque=target_torque,
            limits=limits,
            throttle_value=throttle_raw / 10.0 if throttle_raw else None,
            manual_throttle=manual_throttle,
            fault_sensor_idx=fault_idx if command_id in (
                "inject_fault", "clear_fault") else None,
            fault_type=SensorFaultType(
                fault_type_val) if command_id == "inject_fault" else None
        )
        return cmd

    # ---------------------------------------------------------------
    # Обработчик чтения регистров (0x03)
    # ---------------------------------------------------------------
    def _handle_read_holding_registers(self, data: bytes):
        """
        Разбирает запрос чтения регистров и отправляет ответ,
        содержащий упакованную телеметрию (33 регистра с адреса 100).
        """
        if len(data) < 4:
            return
        start_addr = struct.unpack('>H', data[0:2])[0]
        quantity = struct.unpack('>H', data[2:4])[0]

        # Поддерживаем чтение начиная с адреса 100, 33 регистра
        if start_addr != 100 or quantity != 33:
            return         # можно вернуть ошибку, но мы игнорируем

        # Получаем массив значений регистров из текущей телеметрии
        reg_values = self._telemetry_to_registers()

        # Формируем ответ: [байт-счётчик] [значения...]
        byte_count = quantity * 2
        resp_data = struct.pack('>B', byte_count)
        for r in reg_values:
            resp_data += struct.pack('>H', r)

        resp_frame = build_request_frame(self.slave, 0x03, resp_data)
        self.resp_queue.put(resp_frame)

    def _telemetry_to_registers(self) -> list[int]:
        """
        Преобразует последнюю сохранённую телеметрию в список 16-битных
        значений регистров (всего 33), готовых к вставке в ответ Modbus.
        Если телеметрия отсутствует, возвращает все нули.
        """
        with self._telem_lock:
            tele = self._current_telemetry

        if tele is None:
            return [0] * 33

        regs = [0] * 33
        s = tele.sensors

        # Упаковка float32 в два регистра каждая
        # SensorData: 11 float -> 22 регистра (индексы 0..21)
        self._pack_float(regs, 0, s.timestamp)
        self._pack_float(regs, 2, s.engine_rpm)
        self._pack_float(regs, 4, s.torque)
        self._pack_float(regs, 6, s.engine_temp)
        self._pack_float(regs, 8, s.oil_pressure)
        self._pack_float(regs, 10, s.fuel_pressure)
        self._pack_float(regs, 12, s.boost_pressure)
        self._pack_float(regs, 14, s.dyno_motor_temp)
        self._pack_float(regs, 16, s.resistor_temp)
        self._pack_float(regs, 18, s.oil_level)
        self._pack_float(regs, 20, s.fuel_level)
        regs[22] = s.fault_mask

        regs[23] = tele.state.value           # BreakInState
        regs[24] = tele.mode.value            # BreakInMode
        regs[25] = min(int(tele.throttle_pct * 10), 1000)  # 0..1000
        regs[26] = 0 if tele.dyno_mode == DynoMotorMode.SPIN else 1
        self._pack_float(regs, 27, tele.dyno_speed_or_torque)
        regs[29] = 1 if tele.engine_fan else 0
        regs[30] = 1 if tele.dyno_fan else 0
        regs[31] = 1 if tele.resistor_fan else 0

        # Кодируем активные ошибки в битовую маску
        mask = 0
        for err in tele.errors:
            if "температура ДВС" in err:
                mask |= 0x01
            if "масла" in err or "давление" in err:
                mask |= 0x02
            if "оборотов" in err:
                mask |= 0x04
            if "электродвигател" in err:
                mask |= 0x08
            if "резистор" in err:
                mask |= 0x10
        regs[32] = mask

        return regs

    def _pack_float(self, regs: list, start_reg: int, value: float):
        """Записывает float32 в два последовательных регистра (big‑endian)."""
        b = pack_float32(value)
        regs[start_reg] = (b[0] << 8) | b[1]
        regs[start_reg+1] = (b[2] << 8) | b[3]

    # ---------------------------------------------------------------
    # Управление потоком
    # ---------------------------------------------------------------
    def stop(self):
        """Останавливает поток ведомого."""
        self._running = False
