"""
Модуль virtual_mcu.py — виртуальный микроконтроллер (эмуляция прошивки STM32).

Назначение:
  - Реализует конечный автомат этапов обкатки дизельного двигателя.
  - Обрабатывает высокоуровневые команды, поступающие через очередь (от Modbus-ведомого).
  - Управляет исполнительными механизмами через ActuatorDriver.
  - Выполняет шаги модели двигателя (EngineModel) с учётом обратной связи.
  - Симулирует датчики (SensorSimulator) для получения измеренных значений.
  - Проверяет критические пределы и формирует аварийные/предупредительные сообщения.
  - Передаёт телеметрию в ModbusSlaveAdapter для ответа на запросы мастера.
  - Работает в собственном потоке с фиксированным периодом (по умолчанию 20 мс).
"""

import time
import threading
import queue
from datatypes import *
from engine_model import EngineModel
from sensor_simulator import SensorSimulator
from actuator_driver import ActuatorDriver


# =============================================================================
# Вспомогательный класс: ПИ-регулятор
# =============================================================================
class PIController:
    """
    Пропорционально-интегральный регулятор для автоматического управления
    дроссельной заслонкой в горячих режимах.

    Вход:  заданная частота вращения (setpoint) и фактическая (actual).
    Выход: значение открытия дросселя 0..100 %.

    Интегральная составляющая ограничивается для предотвращения
    неограниченного накопления ошибки (anti-windup).
    """

    def __init__(self, kp: float = 0.05, ki: float = 0.01, max_integral: float = 100.0):
        """
        Параметры:
            kp – пропорциональный коэффициент.
            ki – интегральный коэффициент.
            max_integral – максимальное абсолютное значение интегральной суммы.
        """
        self.kp = kp
        self.ki = ki
        self.max_integral = max_integral
        self.integral = 0.0      # накопленная интегральная ошибка

    def reset(self):
        """Сброс интегральной составляющей (например, при смене этапа)."""
        self.integral = 0.0

    def update(self, setpoint: float, actual: float, dt: float) -> float:
        """
        Вычисляет управляющий сигнал.

        Параметры:
            setpoint – целевое значение (об/мин).
            actual   – текущее фактическое значение (об/мин).
            dt       – временной шаг с момента предыдущего вызова.

        Возвращает:
            Значение открытия дросселя в диапазоне 0.0 .. 100.0.
        """
        error = setpoint - actual

        # Интегрирование с защитой от насыщения
        self.integral += error * dt
        if self.integral > self.max_integral:
            self.integral = self.max_integral
        elif self.integral < -self.max_integral:
            self.integral = -self.max_integral

        output = self.kp * error + self.ki * self.integral
        # Ограничение выхода допустимым диапазоном дросселя
        if output > 100.0:
            output = 100.0
        elif output < 0.0:
            output = 0.0
        return output


# =============================================================================
# Главный класс: виртуальный микроконтроллер
# =============================================================================
class VirtualMCU:
    """
    Эмулирует программу, выполняемую на реальном контроллере (STM32).

    Атрибуты:
        dt              – период основного цикла (сек).
        mc_cmd_queue    – очередь для получения команд от Modbus-ведомого.
        slave_adapter   – ссылка на ModbusSlaveAdapter для обновления телеметрии.
        engine          – модель двигателя (EngineModel).
        sensors         – симулятор датчиков (SensorSimulator).
        actuator_driver – драйвер актуаторов с обратной связью (ActuatorDriver).
        pi_controller   – ПИ-регулятор дросселя (PIController).
        current_mode    – текущий режим обкатки (BreakInMode).
        current_state   – текущее состояние автомата (BreakInState).
        limits          – текущие критические уставки.
        ...             – переменные этапа (длительность, цели).
    """

    def __init__(self,
                 dt: float = 0.02,
                 mc_cmd_queue: queue.Queue = None,
                 slave_adapter=None,
                 slave_id: int = 1):
        self.dt = dt
        self.mc_cmd_queue = mc_cmd_queue or queue.Queue()
        self.slave_adapter = slave_adapter
        self.slave_id = slave_id

        # Компоненты модели и симуляции
        self.engine = EngineModel(ambient_temp=20.0)
        self.sensors = SensorSimulator(self.engine)
        self.actuator_driver = ActuatorDriver()
        self.pi_controller = PIController()

        # Текущие параметры процесса
        self.current_mode = BreakInMode.COLD
        self.current_state = BreakInState.IDLE
        # время начала текущего этапа (монотонное)
        self.phase_start = 0.0
        self.duration = 0.0             # длительность текущего этапа, с
        self.warmup_duration = 5.0      # длительность прогрева, с
        self.target_rpm = 0.0           # целевая частота, об/мин
        self.target_torque = 0.0        # целевой момент, Н·м
        self.limits = CriticalLimits()  # критические уставки

        # Состояния актуаторов (желаемые, до применения драйвера)
        self.throttle = 0.0             # желаемое положение заслонки, %
        self.dyno_mode = DynoMotorMode.SPIN
        self.engine_fan = False
        self.dyno_fan = False
        self.resistor_fan = False

        # Флаги режимов управления
        self.manual_throttle = False    # True – оператор управляет вручную
        self.force_next_stage = False   # True – принудительный переход этапа

        self._stop_event = threading.Event()

    # ---------------------------------------------------------------
    # Обработка команды
    # ---------------------------------------------------------------
    def process_command(self, cmd: MCUCommand):
        """
        Обрабатывает одну команду, полученную из очереди.
        Вызывается в основном цикле.
        """
        # Проверка адресации: команда должна быть адресована этому устройству
        if cmd.slave_id != self.slave_id:
            return

        if cmd.command_id == "start":
            self._handle_start(cmd)
        elif cmd.command_id == "stop":
            self.current_state = BreakInState.IDLE
        elif cmd.command_id == "emergency_stop":
            self.current_state = BreakInState.EMERGENCY
        elif cmd.command_id == "next_stage":
            self.force_next_stage = True
        elif cmd.command_id == "reset_emergency":
            if self.current_state == BreakInState.EMERGENCY:
                self.current_state = BreakInState.IDLE
                self.force_next_stage = False
                self.manual_throttle = False
        elif cmd.command_id == "set_throttle":
            # Ручное управление дросселем
            self.manual_throttle = cmd.manual_throttle
            if cmd.manual_throttle and cmd.throttle_value is not None:
                self.throttle = max(0.0, min(100.0, cmd.throttle_value))
        elif cmd.command_id == "set_mode":
            if cmd.mode:
                self.current_mode = cmd.mode
            if cmd.limits:
                self.limits = cmd.limits
        elif cmd.command_id == "inject_fault":
            if cmd.fault_sensor_idx is not None and cmd.fault_type is not None:
                self.sensors.set_fault(cmd.fault_sensor_idx, cmd.fault_type)
        elif cmd.command_id == "clear_fault":
            if cmd.fault_sensor_idx is not None:
                self.sensors.clear_fault(cmd.fault_sensor_idx)

    def _handle_start(self, cmd: MCUCommand):
        """Логика запуска нового испытания."""
        self.current_mode = cmd.mode or BreakInMode.COLD
        self.duration = cmd.duration_sec or 0.0
        self.warmup_duration = cmd.warmup_duration_sec or 5.0
        self.target_rpm = cmd.target_rpm or 0.0
        self.target_torque = cmd.target_torque or 0.0
        if cmd.limits:
            self.limits = cmd.limits

        # Сброс регулятора и флагов
        self.pi_controller.reset()
        self.manual_throttle = False
        self.force_next_stage = False

        # Выбор начального состояния в зависимости от режима
        if self.current_mode == BreakInMode.COLD:
            self.current_state = BreakInState.COLD_BREAKIN
            self.dyno_mode = DynoMotorMode.SPIN
        elif self.current_mode == BreakInMode.HOT_NOLOAD:
            self.current_state = BreakInState.WARMUP   # начинаем с прогрева
            self.dyno_mode = DynoMotorMode.SPIN
        elif self.current_mode == BreakInMode.HOT_LOAD:
            self.current_state = BreakInState.WARMUP   # прогрев, затем нагрузка
            # тормозной режим будет после прогрева
            self.dyno_mode = DynoMotorMode.BRAKE

        self.phase_start = time.monotonic()

    # ---------------------------------------------------------------
    # Основной цикл (выполняется в отдельном потоке)
    # ---------------------------------------------------------------
    def run(self):
        """
        Главный цикл виртуального контроллера.
        Периодичность – self.dt (20 мс). В каждой итерации:
          1. Обрабатываются все накопившиеся команды.
          2. Если состояние не активное – только отправляется телеметрия.
          3. Обновляется логика управления вентиляторами и дросселем.
          4. Подаются уставки в драйвер актуаторов и получается обратная связь.
          5. Выполняется шаг модели двигателя (с фактическими значениями).
          6. Проверяются аварийные пределы.
          7. Формируется и отправляется телеметрия ведомому адаптеру.
        """
        while not self._stop_event.is_set():
            # 1. Обработка команд
            try:
                while True:
                    cmd = self.mc_cmd_queue.get_nowait()
                    self.process_command(cmd)
            except queue.Empty:
                pass

            # Если процесс не активен – только телеметрия с текущими данными
            if self.current_state in (BreakInState.IDLE, BreakInState.STOPPED, BreakInState.EMERGENCY):
                tele = self._build_telemetry([])
                self._send_telemetry(tele)
                time.sleep(self.dt)
                continue

            # 2. Принудительное переключение этапа (если была команда)
            if self.force_next_stage:
                self._perform_next_stage()

            # 3. Управление вентиляторами и дросселем (автоматический режим)
            self._update_actuators_logic()

            # 4. Применяем уставки к драйверу актуаторов, получаем фактические значения
            setpoints = ActuatorSetpoints(
                throttle=self.throttle,
                target_speed=self.target_rpm if self.current_mode == BreakInMode.COLD else 0.0,
                target_torque=self.target_torque if self.current_mode == BreakInMode.HOT_LOAD else 0.0,
                dyno_mode=self.dyno_mode,
                engine_running=(self.current_state not in (
                    BreakInState.IDLE, BreakInState.COLD_BREAKIN,
                    BreakInState.STOPPED, BreakInState.EMERGENCY
                )),
                engine_fan=self.engine_fan,
                dyno_motor_fan=self.dyno_fan,
                resistor_fan=self.resistor_fan
            )
            self.actuator_driver.apply_setpoints(setpoints, self.dt)
            fb = self.actuator_driver.feedback

            # 5. Шаг модели двигателя с фактическими значениями обратной связи
            effective_setpoints = ActuatorSetpoints(
                throttle=fb.throttle_actual,
                target_speed=fb.dyno_speed_actual,
                target_torque=fb.dyno_torque_actual,
                dyno_mode=setpoints.dyno_mode,
                engine_running=setpoints.engine_running,
                engine_fan=fb.engine_fan_actual,
                dyno_motor_fan=fb.dyno_motor_fan_actual,
                resistor_fan=fb.resistor_fan_actual
            )
            self.engine.step(self.dt, effective_setpoints)

            # 6. Проверка автоматических переходов по времени
            elapsed = time.monotonic() - self.phase_start
            if self.current_state == BreakInState.COLD_BREAKIN and elapsed >= self.duration:
                self.current_state = BreakInState.STOPPED
            elif self.current_state == BreakInState.WARMUP and elapsed >= self.warmup_duration:
                if self.current_mode == BreakInMode.HOT_NOLOAD:
                    self.current_state = BreakInState.HOT_NOLOAD
                elif self.current_mode == BreakInMode.HOT_LOAD:
                    self.current_state = BreakInState.HOT_LOAD
                self.phase_start = time.monotonic()
                self.pi_controller.reset()
            elif self.current_state == BreakInState.HOT_NOLOAD and elapsed >= self.duration:
                self.current_state = BreakInState.STOPPED
            elif self.current_state == BreakInState.HOT_LOAD and elapsed >= self.duration:
                self.current_state = BreakInState.STOPPED

            # 7. Проверка критических пределов
            errors, warnings = self._check_limits(self.sensors.read())

            # Если есть ошибки – аварийная остановка
            if errors:
                self.current_state = BreakInState.EMERGENCY

            # 8. Построение телеметрии и отправка
            tele = self._build_telemetry(errors, warnings, fb)
            self._send_telemetry(tele)

            time.sleep(self.dt)

    # ---------------------------------------------------------------
    # Вспомогательные методы
    # ---------------------------------------------------------------
    def _update_actuators_logic(self):
        """Обновляет состояния вентиляторов и ПИ-регулятор дросселя."""
        s = self.engine.state
        # Вентиляторы включаются, если температура приближается к критической
        self.engine_fan = s.engine_temp > (self.limits.max_engine_temp - 10.0)
        self.dyno_fan = s.dyno_motor_temp > 80.0
        self.resistor_fan = s.resistor_temp > 100.0

        # Автоматическое управление дросселем в горячих режимах
        if self.current_state in (BreakInState.WARMUP, BreakInState.HOT_NOLOAD, BreakInState.HOT_LOAD):
            if not self.manual_throttle:
                target = 800.0 if self.current_state == BreakInState.WARMUP else self.target_rpm
                self.throttle = self.pi_controller.update(
                    target, s.engine_rpm, self.dt)
        else:
            self.throttle = 0.0

    def _perform_next_stage(self):
        """Принудительный переход к следующему этапу."""
        self.force_next_stage = False
        if self.current_state == BreakInState.COLD_BREAKIN:
            self.current_state = BreakInState.STOPPED
        elif self.current_state == BreakInState.WARMUP:
            if self.current_mode == BreakInMode.HOT_NOLOAD:
                self.current_state = BreakInState.HOT_NOLOAD
            elif self.current_mode == BreakInMode.HOT_LOAD:
                self.current_state = BreakInState.HOT_LOAD
            self.phase_start = time.monotonic()
            self.pi_controller.reset()
        elif self.current_state == BreakInState.HOT_NOLOAD:
            self.current_state = BreakInState.STOPPED
        elif self.current_state == BreakInState.HOT_LOAD:
            self.current_state = BreakInState.STOPPED

    def _check_limits(self, sens: SensorData):
        errors = []
        warnings = []
        if sens.engine_temp > self.limits.max_engine_temp:
            errors.append("Критическая температура ДВС")
        if sens.oil_pressure < self.limits.min_oil_pressure or sens.oil_pressure > self.limits.max_oil_pressure:
            errors.append("Давление масла вне допуска")
        if sens.engine_rpm > self.limits.max_engine_rpm:
            errors.append("Превышение оборотов")
        if sens.dyno_motor_temp > self.limits.max_dyno_motor_temp:
            errors.append("Перегрев электродвигателя")
        if sens.resistor_temp > self.limits.max_resistor_temp:
            errors.append("Перегрев резистора")
        if sens.oil_level < 10:
            warnings.append("Низкий уровень масла")
        if sens.fuel_level < 5:
            warnings.append("Низкий уровень топлива")
        return errors, warnings

    def _build_telemetry(self, errors=None, warnings=None, fb: ActuatorFeedback = None):
        if errors is None:
            errors = []
        if warnings is None:
            warnings = []
        sens = self.sensors.read()
        if fb is None:
            fb = self.actuator_driver.feedback
        return MCUTelemetry(
            sensors=sens,
            state=self.current_state,
            mode=self.current_mode,
            throttle_pct=fb.throttle_actual,
            dyno_mode=self.dyno_mode,
            dyno_speed_or_torque=(fb.dyno_speed_actual if self.dyno_mode ==
                                  DynoMotorMode.SPIN else fb.dyno_torque_actual),
            engine_fan=fb.engine_fan_actual,
            dyno_fan=fb.dyno_motor_fan_actual,
            resistor_fan=fb.resistor_fan_actual,
            errors=errors,
            warnings=warnings,
            slave_id=self.slave_id,
            actuator_feedback=fb
        )

    def _send_telemetry(self, tele: MCUTelemetry):
        if self.slave_adapter:
            self.slave_adapter.update_telemetry(tele)

    def stop(self):
        self._stop_event.set()
