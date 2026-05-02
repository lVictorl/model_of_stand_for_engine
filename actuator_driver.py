"""
Модуль actuator_driver.py — драйвер исполнительных механизмов и модель их динамики.

Назначение:
  - Преобразует логические уставки (ActuatorSetpoints) в физические сигналы
    (ШИМ, напряжение, ток), соответствующие реальному промышленному оборудованию.
  - Моделирует динамические характеристики актуаторов:
    * инерционность дроссельной заслонки,
    * разгон/торможение электродвигателя стенда,
    * ограничение скорости изменения тормозного момента,
    * задержки включения/выключения вентиляторов.
  - Предоставляет фактические значения (ActuatorFeedback), используемые
    для замыкания контуров управления и отображения оператору.

При замене на реальное оборудование данный класс заменяется аппаратно-зависимым
драйвером, реализующим те же интерфейсы.
"""

from datatypes import (
    ActuatorSetpoints,
    ActuatorSignals,
    ActuatorFeedback,
    DynoMotorMode
)


class ActuatorDriver:
    """
    Виртуальный драйвер исполнительных механизмов.

    Атрибуты:
        signals  – текущие физические сигналы (ActuatorSignals).
        feedback – текущие фактические значения обратной связи (ActuatorFeedback).

    Параметры динамики (конфигурируются через конструктор):
        throttle_rate      – максимальная скорость перемещения заслонки, %/с.
        dyno_accel         – темп разгона/торможения ЭД, (об/мин)/с.
        torque_slew_rate   – максимальная скорость изменения тормозного момента, (Н·м)/с.
        fan_delay          – задержка переключения вентиляторов, с.
    """

    def __init__(self,
                 throttle_rate: float = 40.0,
                 dyno_accel: float = 500.0,
                 torque_slew_rate: float = 100.0,
                 fan_delay: float = 0.5):
        """
        Инициализация с параметрами инерционности.
        """
        # Физические сигналы (выходы)
        self.signals = ActuatorSignals()
        # Обратная связь (входы)
        self.feedback = ActuatorFeedback()

        # Параметры динамики
        self.throttle_rate = throttle_rate
        self.dyno_accel = dyno_accel
        self.torque_slew_rate = torque_slew_rate
        self.fan_delay = fan_delay

        # Внутренние переменные для отслеживания фактических значений
        self._actual_throttle = 0.0        # текущее положение заслонки, %
        self._actual_speed = 0.0           # текущая скорость ЭД, об/мин
        self._actual_torque = 0.0          # текущий тормозной момент, Н·м

        # Таймеры для задержек вентиляторов (накопленное время с момента смены команды)
        self._fan_timers = {
            'engine': 0.0,
            'dyno': 0.0,
            'resistor': 0.0
        }

        # Текущие команды для вентиляторов (для детектирования смены)
        self._cmd_engine_fan = False
        self._cmd_dyno_fan = False
        self._cmd_resistor_fan = False

    def apply_setpoints(self, sp: ActuatorSetpoints, dt: float):
        """
        Принимает логические уставки и временной шаг dt (сек).
        Обновляет физические сигналы и модель динамики, формируя обратную связь.

        Параметры:
            sp – уставки (желаемые значения).
            dt – шаг по времени, с.
        """
        # -----------------------------------------------------------------
        # 1. Дроссельная заслонка: процент -> ШИМ, движение с ограниченной скоростью
        # -----------------------------------------------------------------
        target_throttle = max(0.0, min(100.0, sp.throttle))

        # Вычисляем ШИМ-заполнение (12 бит: 0..4095)
        pwm = int(target_throttle / 100.0 * 4095)
        self.signals.throttle_pwm_duty = max(0, min(4095, pwm))

        # Движение фактической заслонки к цели
        if target_throttle > self._actual_throttle:
            self._actual_throttle = min(
                target_throttle,
                self._actual_throttle + self.throttle_rate * dt
            )
        else:
            self._actual_throttle = max(
                target_throttle,
                self._actual_throttle - self.throttle_rate * dt
            )

        # -----------------------------------------------------------------
        # 2. Электродвигатель стенда: режимы прокрутки и торможения
        # -----------------------------------------------------------------
        if sp.dyno_mode == DynoMotorMode.SPIN:
            # Режим прокрутки: целевая скорость -> напряжение 0..10 В
            target_speed = sp.target_speed
            voltage = (target_speed / 3000.0) * \
                10.0 if target_speed > 0 else 0.0
            self.signals.dyno_speed_voltage = max(0.0, min(10.0, voltage))
            self.signals.dyno_torque_current = 4.0  # ток покоя
            self.signals.dyno_mode = DynoMotorMode.SPIN

            # Динамика скорости: разгон/торможение с ограничением
            if target_speed > self._actual_speed:
                self._actual_speed = min(
                    target_speed,
                    self._actual_speed + self.dyno_accel * dt
                )
            else:
                self._actual_speed = max(
                    target_speed,
                    self._actual_speed - self.dyno_accel * dt
                )
            self._actual_torque = 0.0

        else:  # DynoMotorMode.BRAKE
            # Режим торможения: целевой момент -> ток 4..20 мА
            target_torque = sp.target_torque
            current = 4.0 + (target_torque / 200.0) * \
                16.0   # 0..200 Н·м -> 4..20 мА
            self.signals.dyno_torque_current = max(4.0, min(20.0, current))
            self.signals.dyno_speed_voltage = 0.0
            self.signals.dyno_mode = DynoMotorMode.BRAKE

            # Динамика момента: изменение с ограниченной скоростью
            if target_torque > self._actual_torque:
                self._actual_torque = min(
                    target_torque,
                    self._actual_torque + self.torque_slew_rate * dt
                )
            else:
                self._actual_torque = max(
                    target_torque,
                    self._actual_torque - self.torque_slew_rate * dt
                )
            self._actual_speed = 0.0

        # -----------------------------------------------------------------
        # 3. Вентиляторы: задержка переключения
        # -----------------------------------------------------------------
        # Обработка каждого вентилятора: если команда изменилась, запускаем таймер;
        # по истечении задержки переключаем состояние.
        # Сопоставление: атрибут setpoints (команда) -> атрибут signals (выход)
        fan_config = [
            ('engine_fan', 'engine_fan_on', 'engine'),
            ('dyno_motor_fan', 'dyno_motor_fan_on', 'dyno'),
            ('resistor_fan', 'resistor_fan_on', 'resistor')
        ]
        for setpoint_attr, signal_attr, timer_key in fan_config:
            # чтение из ActuatorSetpoints
            commanded = getattr(sp, setpoint_attr)
            # Текущее состояние выхода (то, что подаётся на вентилятор)
            # чтение из ActuatorSignals
            current_output = getattr(self.signals, signal_attr)

            if commanded != current_output:
                # Команда сменилась – накапливаем время задержки
                self._fan_timers[timer_key] += dt
                if self._fan_timers[timer_key] >= self.fan_delay:
                    # Задержка истекла – применяем команду
                    setattr(self.signals, signal_attr, commanded)
                    self._fan_timers[timer_key] = 0.0
            else:
                # Команда не менялась – сбрасываем таймер
                self._fan_timers[timer_key] = 0.0

        # -----------------------------------------------------------------
        # 4. Заполнение структуры обратной связи
        # -----------------------------------------------------------------
        self.feedback.throttle_actual = self._actual_throttle
        self.feedback.dyno_speed_actual = self._actual_speed
        self.feedback.dyno_torque_actual = self._actual_torque
        self.feedback.engine_fan_actual = self.signals.engine_fan_on
        self.feedback.dyno_motor_fan_actual = self.signals.dyno_motor_fan_on
        self.feedback.resistor_fan_actual = self.signals.resistor_fan_on
