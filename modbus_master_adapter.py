"""
Модуль modbus_master_adapter.py — Modbus-мастер для связи с ведомым устройством.

Реализует:
  - Отправку команд (MCUCommand) через запись нескольких holding-регистров (0x10).
  - Циклическое чтение телеметрии (MCUTelemetry) через чтение holding-регистров (0x03) с заданного адреса.
  - Тайм-ауты, повторные попытки при отсутствии ответа.
  - Фоновый watchdog для обнаружения потери связи с ведомым.
  - Поддержку нескольких slave_id (опрос нескольких устройств).
  
Обмен происходит через две очереди (req_queue, resp_queue), эмулирующие физический канал.
При реальном использовании вместо очередей подключается драйвер последовательного порта.
"""

import queue
import struct
import time
import threading
from typing import Optional, Callable, Dict

from datatypes import (
    MCUCommand, MCUTelemetry, SensorData, BreakInState, BreakInMode,
    DynoMotorMode, CriticalLimits, ActuatorFeedback
)
from modbus_utils import (
    build_request_frame, parse_response_frame,
    pack_float32, unpack_float32, calc_crc16
)


class ModbusMasterAdapter:
    """
    Modbus RTU Master.

    Преобразует высокоуровневые команды в кадры Modbus,
    отправляет их в req_queue и ожидает ответа в resp_queue.
    Телеметрия запрашивается периодически.

    Параметры конструктора:
        req_queue          – очередь для отправки кадров ведомому.
        resp_queue         – очередь для приёма ответов от ведомого.
        slave_ids          – список адресов опрашиваемых устройств.
        on_connection_lost – callback при потере связи (вызывается без аргументов).
    """

    def __init__(self,
                 req_queue: queue.Queue,
                 resp_queue: queue.Queue,
                 slave_ids: Optional[list] = None,
                 on_connection_lost: Optional[Callable[[], None]] = None):
        self.req_queue = req_queue
        self.resp_queue = resp_queue
        self.slave_ids = slave_ids if slave_ids else [1]
        self.on_connection_lost = on_connection_lost

        # Таймауты и повторы
        self.command_timeout = 0.3
        self.max_command_retries = 3
        self.response_timeout = 0.5
        self.max_response_retries = 2

        # Watchdog
        self.watchdog_interval = 1.0
        self.max_watchdog_failures = 3
        self.watchdog_fail_counts = {sid: 0 for sid in self.slave_ids}
        self.connection_ok = {sid: True for sid in self.slave_ids}
        self._watchdog_running = False
        self._watchdog_thread = None

    # -----------------------------------------------------------------------
    # Отправка команд
    # -----------------------------------------------------------------------

    def send_command(self, cmd: MCUCommand):
        """
        Отправляет MCUCommand ведомому с указанным slave_id.
        При неудаче после max_command_retries попыток возбуждается ConnectionError.
        """
        slave = cmd.slave_id
        frame = self._build_command_frame(cmd)
        for attempt in range(self.max_command_retries):
            self.req_queue.put(frame)
            if self._wait_command_ack(slave):
                self.connection_ok[slave] = True
                return
            time.sleep(0.05)
        # все попытки исчерпаны
        self.connection_ok[slave] = False
        if self.on_connection_lost:
            self.on_connection_lost()
        raise ConnectionError(
            f"Slave {slave} не отвечает на команду {cmd.command_id}")

    def _wait_command_ack(self, slave: int) -> bool:
        """Ожидает эхо-ответ (функция 0x10) от указанного slave."""
        deadline = time.monotonic() + self.command_timeout
        while time.monotonic() < deadline:
            try:
                frame = self.resp_queue.get(timeout=self.command_timeout)
                addr, func, _ = parse_response_frame(frame)
                if addr == slave and func == 0x10:
                    return True
            except queue.Empty:
                break
            except ValueError:
                # CRC ошибка — игнорируем
                continue
        return False

    def _build_command_frame(self, cmd: MCUCommand) -> bytes:
        """Преобразует MCUCommand в Modbus-кадр записи регистров (0x10)."""
        # Сопоставление строк -> числовой код
        cmd_map = {
            "start": 1, "stop": 2, "emergency_stop": 3,
            "next_stage": 4, "reset_emergency": 5,
            "set_throttle": 6, "set_mode": 7,
            "inject_fault": 8, "clear_fault": 9
        }
        regs = [0] * 32               # под команду достаточно 32 регистров
        regs[0] = cmd_map.get(cmd.command_id, 0)
        regs[1] = cmd.mode.value if cmd.mode else 0
        # duration_sec
        self._set_float(regs, 2, cmd.duration_sec or 0.0)
        # warmup_duration_sec
        self._set_float(regs, 4, cmd.warmup_duration_sec or 0.0)
        # target_rpm
        self._set_float(regs, 6, cmd.target_rpm or 0.0)
        # target_torque
        self._set_float(regs, 8, cmd.target_torque or 0.0)
        # CriticalLimits
        if cmd.limits:
            lim = cmd.limits
            self._set_float(regs, 10, lim.max_engine_temp)
            self._set_float(regs, 12, lim.min_oil_pressure)
            self._set_float(regs, 14, lim.max_oil_pressure)
            self._set_float(regs, 16, lim.min_fuel_pressure)
            self._set_float(regs, 18, lim.max_fuel_pressure)
            self._set_float(regs, 20, lim.max_boost_pressure)
            self._set_float(regs, 22, lim.max_engine_rpm)
            self._set_float(regs, 24, lim.max_dyno_motor_temp)
            self._set_float(regs, 26, lim.max_resistor_temp)
        # throttle_value
        regs[28] = min(int((cmd.throttle_value or 0.0) * 10), 1000)
        # manual_throttle
        regs[29] = 1 if cmd.manual_throttle else 0
        # fault_sensor_idx, fault_type
        regs[30] = cmd.fault_sensor_idx if cmd.fault_sensor_idx is not None else 0
        regs[31] = cmd.fault_type.value if cmd.fault_type else 0

        # Формируем data для функции 0x10: стартовый адрес 0, количество 32
        # адрес, кол-во, байт-счётчик (32*2=64)
        data = struct.pack('>HHB', 0, 32, 64)
        for r in regs:
            data += struct.pack('>H', r)
        return build_request_frame(cmd.slave_id, 0x10, data)

    def _set_float(self, regs: list, start_addr: int, value: float):
        """Записывает float32 в два последовательных регистра (big-endian)."""
        b = pack_float32(value)
        regs[start_addr] = (b[0] << 8) | b[1]
        regs[start_addr+1] = (b[2] << 8) | b[3]

    # -----------------------------------------------------------------------
    # Чтение телеметрии
    # -----------------------------------------------------------------------

    def read_telemetry(self, slave_id: int) -> Optional[MCUTelemetry]:
        """Запрашивает телеметрию у одного slave. Возвращает None при неудаче."""
        for attempt in range(self.max_response_retries):
            tele = self._try_read_telemetry(slave_id)
            if tele is not None:
                self.watchdog_fail_counts[slave_id] = 0
                self.connection_ok[slave_id] = True
                return tele
            time.sleep(0.02)
        self.watchdog_fail_counts[slave_id] += 1
        if (self.watchdog_fail_counts[slave_id] >= self.max_watchdog_failures
                and self.connection_ok[slave_id]):
            self.connection_ok[slave_id] = False
            if self.on_connection_lost:
                self.on_connection_lost()
        return None

    def _try_read_telemetry(self, slave: int) -> Optional[MCUTelemetry]:
        """Одна попытка чтения 33 регистров начиная с адреса 100."""
        data = struct.pack('>HH', 100, 33)        # 33 регистра
        frame = build_request_frame(slave, 0x03, data)
        self.req_queue.put(frame)
        try:
            response = self.resp_queue.get(timeout=self.response_timeout)
            _, func, payload = parse_response_frame(response)
            if func == 0x03 and len(payload) >= 1:
                # первый байт — количество байт данных (66)
                databytes = payload[1:1+66]
                return self._parse_telemetry(databytes)
        except (queue.Empty, ValueError):
            pass
        return None

    def read_all_telemetry(self) -> Dict[int, MCUTelemetry]:
        """Опрашивает все slave_ids и возвращает словарь {slave_id: MCUTelemetry}."""
        result = {}
        for sid in self.slave_ids:
            tele = self.read_telemetry(sid)
            if tele:
                result[sid] = tele
        return result

    def _parse_telemetry(self, data: bytes) -> MCUTelemetry:
        """Разбирает 66 байт (33 регистра) в структуру MCUTelemetry."""
        def u16(reg_addr):
            return (data[reg_addr*2] << 8) | data[reg_addr*2+1]

        sensors = SensorData(
            timestamp=unpack_float32(data, 0),
            engine_rpm=unpack_float32(data, 4),
            torque=unpack_float32(data, 8),
            engine_temp=unpack_float32(data, 12),
            oil_pressure=unpack_float32(data, 16),
            fuel_pressure=unpack_float32(data, 20),
            boost_pressure=unpack_float32(data, 24),
            dyno_motor_temp=unpack_float32(data, 28),
            resistor_temp=unpack_float32(data, 32),
            oil_level=unpack_float32(data, 36),
            fuel_level=unpack_float32(data, 40),
            fault_mask=u16(22)          # регистр 122
        )
        state = BreakInState(u16(23))         # регистр 123
        mode = BreakInMode(u16(24))           # регистр 124
        throttle_pct = u16(25) / 10.0         # регистр 125
        dyno_mode = DynoMotorMode(u16(26))    # регистр 126
        dyno_val = unpack_float32(data, 27*2)  # регистры 127-128
        engine_fan = bool(u16(29))            # регистр 129
        dyno_fan = bool(u16(30))              # регистр 130
        resistor_fan = bool(u16(31))          # регистр 131
        errors_mask = u16(32)                 # регистр 132

        errors = []
        if errors_mask & 0x01:
            errors.append("Критическая температура ДВС")
        if errors_mask & 0x02:
            errors.append("Давление масла вне допуска")
        if errors_mask & 0x04:
            errors.append("Превышение оборотов")
        if errors_mask & 0x08:
            errors.append("Перегрев электродвигателя")
        if errors_mask & 0x10:
            errors.append("Перегрев резистора")
        # ... остальные при необходимости

        return MCUTelemetry(
            sensors=sensors,
            state=state,
            mode=mode,
            throttle_pct=throttle_pct,
            dyno_mode=dyno_mode,
            dyno_speed_or_torque=dyno_val,
            engine_fan=engine_fan,
            dyno_fan=dyno_fan,
            resistor_fan=resistor_fan,
            errors=errors,
            warnings=[],
            slave_id=1,
            actuator_feedback=None   # пока не включено в ответ
        )

    # -----------------------------------------------------------------------
    # Watchdog
    # -----------------------------------------------------------------------

    def start_watchdog(self):
        if not self._watchdog_running:
            self._watchdog_running = True
            self._watchdog_thread = threading.Thread(
                target=self._watchdog_loop, daemon=True)
            self._watchdog_thread.start()

    def stop_watchdog(self):
        self._watchdog_running = False

    def _watchdog_loop(self):
        while self._watchdog_running:
            for sid in self.slave_ids:
                # Пинг: чтение одного регистра (адрес 100)
                frame = build_request_frame(
                    sid, 0x03, struct.pack('>HH', 100, 1))
                self.req_queue.put(frame)
                try:
                    resp = self.resp_queue.get(timeout=0.5)
                    addr, func, _ = parse_response_frame(resp)
                    if addr == sid and func == 0x03:
                        self.watchdog_fail_counts[sid] = 0
                        self.connection_ok[sid] = True
                    else:
                        self.watchdog_fail_counts[sid] += 1
                except (queue.Empty, ValueError):
                    self.watchdog_fail_counts[sid] += 1

                if (self.watchdog_fail_counts[sid] >= self.max_watchdog_failures
                        and self.connection_ok[sid]):
                    self.connection_ok[sid] = False
                    if self.on_connection_lost:
                        self.on_connection_lost()
            time.sleep(self.watchdog_interval)
