"""
Модуль controller.py — High‑Level контроллер (интерфейс для GUI).

Назначение:
  - Предоставить графическому интерфейсу простой и понятный набор методов
    для управления процессом обкатки.
  - Абстрагировать транспортный уровень: GUI не знает, как именно отправляются
    команды — через очередь, Modbus или реальный COM‑порт.
  - Выполнять валидацию входных данных и формировать корректные объекты MCUCommand.
  - Обрабатывать ошибки связи, пробрасывая исключения наверх для отображения
    в диалоговых окнах.

Использование:
  controller = HighLevelController(transport=modbus_master_adapter, default_slave=1)
  controller.start(mode, duration, target, limits)  # запуск обкатки
  controller.stop()                                  # остановка
  ...
"""

from datatypes import (
    MCUCommand, BreakInMode, CriticalLimits, SensorFaultType
)


class HighLevelController:
    """
    Контроллер верхнего уровня.

    Параметры конструктора:
        transport      – объект, реализующий метод send_command(MCUCommand).
                         Обычно это ModbusMasterAdapter, но может быть и другой
                         адаптер, соответствующий интерфейсу.
        default_slave  – адрес ведомого Modbus по умолчанию.
    """

    def __init__(self, transport, default_slave: int = 1):
        self.transport = transport
        self.default_slave = default_slave

    # ------------------------------------------------------------------
    # Запуск процесса обкатки
    # ------------------------------------------------------------------
    def start(self,
              mode: BreakInMode,
              duration: float,
              target: float,
              limits: CriticalLimits,
              warmup: float = 5.0,
              slave_id: int = None):
        """
        Запускает новый цикл обкатки.

        Параметры:
            mode     – режим (COLD / HOT_NOLOAD / HOT_LOAD).
            duration – длительность основного этапа, с.
            target   – целевая частота вращения (об/мин) для холодной и горячей без нагрузки,
                       или крутящий момент (Н·м) для горячей с нагрузкой.
            limits   – критические уставки.
            warmup   – длительность прогрева, с (только для горячих режимов).
            slave_id – адрес устройства (если отличается от default_slave).

        Исключения:
            ValueError – если параметры не прошли валидацию в MCUCommand.
            ConnectionError – если нет связи с устройством.
        """
        # Определяем, что передаём в target_rpm и target_torque
        if mode == BreakInMode.HOT_LOAD:
            target_rpm = 1500.0          # фиксированное значение для примера;
            # в реальном GUI будет отдельное поле
            target_torque = target
        else:
            target_rpm = target
            target_torque = 0.0

        # Создаём команду (валидация происходит автоматически в __post_init__)
        cmd = MCUCommand(
            command_id="start",
            slave_id=slave_id if slave_id is not None else self.default_slave,
            mode=mode,
            duration_sec=duration,
            warmup_duration_sec=warmup if mode != BreakInMode.COLD else 0.0,
            target_rpm=target_rpm,
            target_torque=target_torque,
            limits=limits
        )
        self.transport.send_command(cmd)

    # ------------------------------------------------------------------
    # Остановка
    # ------------------------------------------------------------------
    def stop(self, slave_id: int = None):
        """Плавная остановка процесса (переход в IDLE)."""
        cmd = MCUCommand(
            command_id="stop",
            slave_id=slave_id or self.default_slave
        )
        self.transport.send_command(cmd)

    # ------------------------------------------------------------------
    # Аварийный останов
    # ------------------------------------------------------------------
    def emergency_stop(self, slave_id: int = None):
        """Немедленный аварийный останов."""
        cmd = MCUCommand(
            command_id="emergency_stop",
            slave_id=slave_id or self.default_slave
        )
        self.transport.send_command(cmd)

    # ------------------------------------------------------------------
    # Принудительный переход к следующему этапу
    # ------------------------------------------------------------------
    def next_stage(self, slave_id: int = None):
        """Завершает текущий этап досрочно и переходит к следующему."""
        cmd = MCUCommand(
            command_id="next_stage",
            slave_id=slave_id or self.default_slave
        )
        self.transport.send_command(cmd)

    # ------------------------------------------------------------------
    # Сброс аварийного состояния
    # ------------------------------------------------------------------
    def reset_emergency(self, slave_id: int = None):
        """Выход из EMERGENCY обратно в IDLE."""
        cmd = MCUCommand(
            command_id="reset_emergency",
            slave_id=slave_id or self.default_slave
        )
        self.transport.send_command(cmd)

    # ------------------------------------------------------------------
    # Ручное управление дроссельной заслонкой
    # ------------------------------------------------------------------
    def set_throttle_manual(self, value: float, manual: bool, slave_id: int = None):
        """
        Переключает режим управления дросселем.

        Параметры:
            value  – положение заслонки 0..100 % (используется при manual=True).
            manual – True – ручное управление, False – автоматическое.
        """
        cmd = MCUCommand(
            command_id="set_throttle",
            slave_id=slave_id or self.default_slave,
            throttle_value=value if manual else 0.0,
            manual_throttle=manual
        )
        self.transport.send_command(cmd)

    # ------------------------------------------------------------------
    # Инжекция отказов датчиков (для тестирования)
    # ------------------------------------------------------------------
    def inject_fault(self, sensor_index: int, fault_type: SensorFaultType, slave_id: int = None):
        """Включает неисправность указанного датчика."""
        cmd = MCUCommand(
            command_id="inject_fault",
            slave_id=slave_id or self.default_slave,
            fault_sensor_idx=sensor_index,
            fault_type=fault_type
        )
        self.transport.send_command(cmd)

    def clear_fault(self, sensor_index: int, slave_id: int = None):
        """Снимает неисправность с указанного датчика."""
        cmd = MCUCommand(
            command_id="clear_fault",
            slave_id=slave_id or self.default_slave,
            fault_sensor_idx=sensor_index
        )
        self.transport.send_command(cmd)
