"""
Модуль datatypes.py — центральное хранилище всех перечислений и структур данных
SCADA-системы обкатки дизельного двигателя.

Все типы спроектированы как «плоские» (Plain Old Data) с использованием
@dataclass для обеспечения строгой типизации, простоты сериализации и
переносимости на C++.  Поля имеют однозначные размеры и диапазоны,
соответствующие промышленному протоколу Modbus RTU.

Версия API: 1.0
"""

from dataclasses import dataclass, field
from typing import List, Optional
from enum import Enum, auto
import time


# ---------------------------------------------------------------------------
# Перечисления (Enum) — все значения кодируются 16-битными целыми
# ---------------------------------------------------------------------------

class BreakInMode(Enum):
    """Режимы обкатки."""
    COLD = 0                    # Холодная обкатка
    HOT_NOLOAD = 1              # Горячая без нагрузки
    HOT_LOAD = 2                # Горячая под нагрузкой

    @property
    def display_name(self) -> str:
        """Возвращает русскоязычное название для GUI."""
        names = {
            BreakInMode.COLD: "Холодная обкатка",
            BreakInMode.HOT_NOLOAD: "Горячая без нагрузки",
            BreakInMode.HOT_LOAD: "Горячая под нагрузкой",
        }
        return names[self]


class BreakInState(Enum):
    """Состояния конечного автомата процесса обкатки."""
    IDLE = 0                    # Остановлен / ожидание
    COLD_BREAKIN = 1            # Холодная обкатка
    WARMUP = 2                  # Прогрев
    HOT_NOLOAD = 3              # Горячая без нагрузки
    HOT_LOAD = 4                # Горячая с нагрузкой
    STOPPED = 5                 # Нормальное завершение
    EMERGENCY = 6               # Аварийный останов


class DynoMotorMode(Enum):
    """Режимы работы электродвигателя стенда."""
    SPIN = 0                    # Прокрутка внешним мотором
    BRAKE = 1                   # Торможение (создание нагрузки)


class SensorFaultType(Enum):
    """Типы моделируемых неисправностей датчиков."""
    NONE = 0                    # Нет неисправности
    OPEN_CIRCUIT = 1            # Обрыв (значение NaN)
    SHORT_CIRCUIT = 2           # Короткое замыкание (экстремально высокое значение)
    OUT_OF_RANGE = 3            # Уход диапазона (некорректные показания)


# ---------------------------------------------------------------------------
# Структуры данных (@dataclass) — строгая типизация, фиксированные размеры
# ---------------------------------------------------------------------------

@dataclass
class CriticalLimits:
    """Критические значения, настраиваемые оператором перед испытанием."""
    max_engine_temp: float = 95.0           # °C
    min_oil_pressure: float = 0.8           # бар
    max_oil_pressure: float = 6.0           # бар
    min_fuel_pressure: float = 2.0          # бар
    max_fuel_pressure: float = 5.0          # бар
    max_boost_pressure: float = 2.5         # бар
    max_engine_rpm: float = 4000.0          # об/мин
    max_dyno_motor_temp: float = 150.0      # °C
    max_resistor_temp: float = 200.0        # °C


@dataclass
class SensorData:
    """
    Пакет показаний всех датчиков в один момент времени.
    Все величины представлены в физических единицах (СИ).
    """
    timestamp: float                # монотонное время, с
    engine_rpm: float               # об/мин
    torque: float                   # Н·м
    engine_temp: float              # °C
    oil_pressure: float             # бар
    fuel_pressure: float            # бар
    boost_pressure: float           # бар (наддув)
    dyno_motor_temp: float          # °C
    resistor_temp: float            # °C
    oil_level: float                # %
    fuel_level: float               # %
    fault_mask: int = 0             # битовая маска неисправностей (0..63)


@dataclass
class ActuatorSetpoints:
    """
    Логические уставки для исполнительных механизмов.
    Подаются на вход драйвера актуаторов и модели двигателя.
    """
    throttle: float = 0.0                # 0..100 %
    target_speed: float = 0.0            # об/мин (для прокрутки)
    target_torque: float = 0.0           # Н·м (для торможения)
    dyno_mode: DynoMotorMode = DynoMotorMode.SPIN
    engine_running: bool = False
    engine_fan: bool = False
    dyno_motor_fan: bool = False
    resistor_fan: bool = False


@dataclass
class ActuatorSignals:
    """
    Физические сигналы, подаваемые непосредственно на оборудование.
    Рассчитываются драйвером актуаторов на основе ActuatorSetpoints.
    """
    throttle_pwm_duty: int = 0           # 0..4095 (12-битный ШИМ)
    dyno_mode: DynoMotorMode = DynoMotorMode.SPIN
    dyno_speed_voltage: float = 0.0      # 0..10 В (скорость)
    dyno_torque_current: float = 4.0     # 4..20 мА (тормозной момент)
    engine_fan_on: bool = False
    dyno_motor_fan_on: bool = False
    resistor_fan_on: bool = False


@dataclass
class ActuatorFeedback:
    """
    Фактические значения, полученные от датчиков обратной связи
    исполнительных механизмов. Используется для замыкания контуров.
    """
    throttle_actual: float = 0.0         # 0..100 %
    dyno_speed_actual: float = 0.0       # об/мин (фактическая скорость ЭД)
    dyno_torque_actual: float = 0.0      # Н·м (фактический тормозной момент)
    engine_fan_actual: bool = False
    dyno_motor_fan_actual: bool = False
    resistor_fan_actual: bool = False


@dataclass
class MCUCommand:
    """
    Команда от ПК (High‑Level Controller) к микроконтроллеру.
    Передаётся через Modbus записью регистров (функция 0x10).
    Валидация выполняется автоматически при создании экземпляра.
    """
    command_id: str                     # 'start','stop','emergency_stop','next_stage',
                                        # 'reset_emergency','set_throttle','set_mode',
                                        # 'inject_fault','clear_fault'
    slave_id: int = 1                   # адрес ведомого Modbus (1..247)
    mode: Optional[BreakInMode] = None
    duration_sec: Optional[float] = None
    warmup_duration_sec: Optional[float] = None
    target_rpm: Optional[float] = None
    target_torque: Optional[float] = None
    limits: Optional[CriticalLimits] = None
    throttle_value: Optional[float] = None    # 0..100 % (для ручного управления)
    manual_throttle: bool = False
    fault_sensor_idx: Optional[int] = None    # 0..5
    fault_type: Optional[SensorFaultType] = None

    def __post_init__(self):
        """Автоматическая проверка корректности полей после инициализации."""
        # Проверка command_id
        valid_commands = {
            "start", "stop", "emergency_stop", "next_stage",
            "reset_emergency", "set_throttle", "set_mode",
            "inject_fault", "clear_fault"
        }
        if self.command_id not in valid_commands:
            raise ValueError(f"Недопустимый command_id: {self.command_id}")

        # Проверка slave_id
        if not (1 <= self.slave_id <= 247):
            raise ValueError(f"slave_id должен быть 1..247, получено {self.slave_id}")

        # Длительности (если заданы)
        if self.duration_sec is not None and self.duration_sec <= 0:
            raise ValueError("duration_sec должна быть > 0")
        if self.warmup_duration_sec is not None and self.warmup_duration_sec < 0:
            raise ValueError("warmup_duration_sec не может быть отрицательной")

        # Целевые параметры
        if self.target_rpm is not None and not (0 <= self.target_rpm <= 6000):
            raise ValueError(f"target_rpm вне диапазона 0..6000: {self.target_rpm}")
        if self.target_torque is not None and self.target_torque < 0:
            raise ValueError("target_torque не может быть отрицательным")

        # Ручное управление дросселем
        if self.throttle_value is not None and not (0.0 <= self.throttle_value <= 100.0):
            raise ValueError(f"throttle_value должно быть 0..100, получено {self.throttle_value}")
        if self.manual_throttle and self.throttle_value is None:
            raise ValueError("manual_throttle=True требует указания throttle_value")

        # Дополнительная логика для старта
        if self.command_id == "start":
            if self.mode is None:
                raise ValueError("Для команды start необходимо указать mode")
            if self.duration_sec is None:
                raise ValueError("Для команды start необходимо указать duration_sec")
            if self.mode == BreakInMode.COLD and self.target_rpm is None:
                raise ValueError("Холодная обкатка требует target_rpm")
            if self.mode == BreakInMode.HOT_NOLOAD and self.target_rpm is None:
                raise ValueError("Горячая без нагрузки требует target_rpm")
            if self.mode == BreakInMode.HOT_LOAD:
                if self.target_torque is None:
                    raise ValueError("Горячая с нагрузкой требует target_torque")

        # Проверка полей инжекции отказов
        if self.command_id == "inject_fault":
            if self.fault_sensor_idx is None or self.fault_type is None:
                raise ValueError("inject_fault требует fault_sensor_idx и fault_type")
            if not (0 <= self.fault_sensor_idx <= 5):
                raise ValueError("fault_sensor_idx должен быть 0..5")
        if self.command_id == "clear_fault" and self.fault_sensor_idx is None:
            raise ValueError("clear_fault требует fault_sensor_idx")


@dataclass
class MCUTelemetry:
    """
    Пакет телеметрии, регулярно отправляемый микроконтроллером (ведомым) по запросу мастера.
    Содержит полный срез состояния стенда.
    """
    sensors: SensorData
    state: BreakInState
    mode: BreakInMode
    throttle_pct: float                                 # фактическое положение заслонки, %
    dyno_mode: DynoMotorMode
    dyno_speed_or_torque: float                         # об/мин или Н·м (в зависимости от режима)
    engine_fan: bool
    dyno_fan: bool
    resistor_fan: bool
    errors: List[str] = field(default_factory=list)     # список активных аварий
    warnings: List[str] = field(default_factory=list)   # список предупреждений
    slave_id: int = 1                                   # идентификатор устройства-источника
    actuator_feedback: Optional[ActuatorFeedback] = None  # подробная обратная связь (если доступна)


@dataclass
class SessionInfo:
    """Метаинформация об одной сессии испытания, необходимая для отчёта."""
    operator: str
    mode: BreakInMode
    duration: float
    warmup_duration: float
    target: float
    limits: CriticalLimits
    start_time: float = 0.0
    end_time: float = 0.0
    final_state: BreakInState = BreakInState.IDLE
    csv_filename: str = ""