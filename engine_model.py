"""
Модуль engine_model.py — математическая модель дизельного двигателя и испытательного стенда.

Реализует класс EngineModel, который на каждом временном шаге dt пересчитывает:
- обороты двигателя (engine_rpm)
- крутящий момент на валу (torque)
- температуру двигателя, электродвигателя стенда и тормозного резистора
- давление масла, топлива и наддува
- уровни масла и топлива

Все физические величины выражены в единицах СИ (об/мин, Н·м, °C, бар, %).
Модель не содержит логики управления или проверки аварий — только физика.
"""

import time
from datatypes import SensorData, ActuatorSetpoints, DynoMotorMode


class EngineModel:
    """
    Математическая модель двигателя и стенда.

    Атрибуты состояния (обновляются в методе step):
        engine_rpm: float         — частота вращения коленчатого вала, об/мин
        torque: float             — измеряемый крутящий момент на валу, Н·м
        engine_temp: float        — температура охлаждающей жидкости ДВС, °C
        oil_pressure: float       — давление масла, бар
        fuel_pressure: float      — давление топлива, бар
        boost_pressure: float     — давление наддува, бар
        dyno_motor_temp: float    — температура электродвигателя стенда, °C
        resistor_temp: float      — температура тормозного резистора, °C
        oil_level: float          — уровень масла, %
        fuel_level: float         — уровень топлива, %
    """

    def __init__(self, ambient_temp: float = 20.0):
        """
        Инициализация модели.

        Параметры:
            ambient_temp: температура окружающей среды, °C (по умолчанию 20.0).
        """
        self._ambient = ambient_temp

        # Состояние двигателя
        self.engine_rpm = 0.0
        self.torque = 0.0
        self.engine_temp = ambient_temp
        self.oil_pressure = 1.5       # начальное давление масла при неработающем двигателе
        self.fuel_pressure = 3.0      # топливная система создаёт минимальное давление
        self.boost_pressure = 0.0
        self.dyno_motor_temp = ambient_temp
        self.resistor_temp = ambient_temp
        self.oil_level = 100.0        # начальный уровень масла, %
        self.fuel_level = 100.0       # начальный уровень топлива, %

        # -----------------------------------------------------------------
        # Конфигурационные коэффициенты (могут быть вынесены в настройки)
        # -----------------------------------------------------------------
        self.inertia_tau = 0.3          # постоянная времени разгона при холодной прокрутке
        self.friction_coeff = 0.02      # коэффициент трения (Н·м / (об/мин))
        self.engine_torque_gain = 0.6   # крутящий момент ДВС на 1% открытия дросселя
        self.j_inertia = 0.5            # момент инерции маховика, кг·м² (J)

        # Тепловые коэффициенты
        # скорость нагрева ДВС от сгорания, °C/с на 1% дросселя
        self.heat_from_throttle = 0.015
        self.natural_cooling = 0.005     # коэффициент естественного охлаждения, 1/с
        # коэффициент принудительного охлаждения вентилятором, 1/с
        self.fan_cooling_rate = 0.03

        # Электрический мотор и резистор
        self.dyno_heat_factor = 0.0002   # преобразование тормозной мощности в нагрев

    @property
    def state(self) -> SensorData:
        """
        Возвращает текущие истинные (без шума) показания всех датчиков
        в виде структуры SensorData.  Используется виртуальным MCU и симулятором датчиков.
        """
        return SensorData(
            timestamp=time.monotonic(),
            engine_rpm=self.engine_rpm,
            torque=self.torque,
            engine_temp=self.engine_temp,
            oil_pressure=self.oil_pressure,
            fuel_pressure=self.fuel_pressure,
            boost_pressure=self.boost_pressure,
            dyno_motor_temp=self.dyno_motor_temp,
            resistor_temp=self.resistor_temp,
            oil_level=self.oil_level,
            fuel_level=self.fuel_level,
            fault_mask=0          # модель не управляет отказами
        )

    def step(self, dt: float, cmd: ActuatorSetpoints):
        """
        Выполняет один шаг численного интегрирования длительностью dt (секунд).

        Параметры:
            dt  — шаг по времени, с.
            cmd — текущие логические уставки от системы управления.
        """
        # -----------------------------------------------------------------
        # 1. Обработка дроссельной заслонки
        # -----------------------------------------------------------------
        throttle = max(0.0, min(100.0, cmd.throttle))

        # -----------------------------------------------------------------
        # 2. Расчёт крутящего момента двигателя и момента сопротивления
        # -----------------------------------------------------------------
        if cmd.engine_running:
            # Двигатель заведён: момент пропорционален дросселю
            engine_torque = throttle * self.engine_torque_gain   # Н·м
        else:
            engine_torque = 0.0

        # Момент трения (сопротивление в подшипниках, поршневой группы)
        friction_torque = self.engine_rpm * self.friction_coeff

        # -----------------------------------------------------------------
        # 3. Динамика оборотов
        # -----------------------------------------------------------------
        if not cmd.engine_running:
            # Режим холодной прокрутки: внешний электродвигатель задаёт целевую скорость.
            # Модель первого порядка: dω/dt = (ω_target - ω) / τ
            target_rpm = cmd.target_speed
            self.engine_rpm += (target_rpm - self.engine_rpm) * \
                (dt / self.inertia_tau)
            # Момент на валу: момент сопротивления плюс базовое смещение
            self.torque = friction_torque + 5.0
        else:
            # Двигатель запущен — баланс моментов:
            # J * dω/dt = M_двиг - M_нагрузки - M_трения
            if cmd.dyno_mode == DynoMotorMode.BRAKE:
                load_torque = cmd.target_torque
            else:
                load_torque = 0.0

            net_torque = engine_torque - load_torque - friction_torque
            # dω/dt = net_torque / J
            self.engine_rpm += net_torque * (dt / self.j_inertia)

            # Измеряемый момент на валу:
            if cmd.dyno_mode == DynoMotorMode.BRAKE:
                self.torque = load_torque   # при торможении момент равен тормозному
            else:
                self.torque = engine_torque  # без нагрузки — чистый момент двигателя

        # Обороты не могут быть отрицательными
        self.engine_rpm = max(0.0, self.engine_rpm)

        # -----------------------------------------------------------------
        # 4. Тепловая модель ДВС
        # -----------------------------------------------------------------
        if cmd.engine_running:
            heat = throttle * self.heat_from_throttle          # нагрев от сгорания
        else:
            heat = 0.0

        # Естественное охлаждение пропорционально разности температур
        cooling = self.natural_cooling * (self.engine_temp - self._ambient)
        # Принудительное охлаждение вентилятором (если включён)
        fan_cool = self.fan_cooling_rate * \
            (self.engine_temp - self._ambient) if cmd.engine_fan else 0.0

        # Обновление температуры: dT/dt = heat - cooling - fan_cool
        self.engine_temp += (heat - cooling - fan_cool) * dt

        # -----------------------------------------------------------------
        # 5. Давления масла, топлива и наддува
        # -----------------------------------------------------------------
        # Давление масла: растёт с оборотами, падает с ростом температуры
        self.oil_pressure = 1.5 + 0.0005 * self.engine_rpm - \
            0.005 * (self.engine_temp - 20.0)
        self.oil_pressure = max(0.0, self.oil_pressure)

        # Давление топлива: почти постоянно, незначительно зависит от оборотов
        self.fuel_pressure = 3.0 + 0.0001 * self.engine_rpm

        # Давление наддува: появляется при оборотах выше 1000 об/мин и зависит от дросселя
        if cmd.engine_running and self.engine_rpm > 1000.0:
            self.boost_pressure = 0.8 * \
                (self.engine_rpm - 1000.0) / 3000.0 * (throttle / 100.0)
        else:
            self.boost_pressure = 0.0

        # -----------------------------------------------------------------
        # 6. Расход масла и топлива, обновление уровней
        # -----------------------------------------------------------------
        if cmd.engine_running:
            # Масло расходуется медленно, пропорционально нагрузке (дросселю)
            self.oil_level -= 0.001 * throttle * dt
            # Топливо расходуется быстрее
            self.fuel_level -= 0.005 * throttle * dt

        # Уровни не могут быть отрицательными
        self.oil_level = max(0.0, self.oil_level)
        self.fuel_level = max(0.0, self.fuel_level)

        # -----------------------------------------------------------------
        # 7. Нагрев электродвигателя стенда и тормозного резистора
        # -----------------------------------------------------------------
        if cmd.engine_running and cmd.dyno_mode == DynoMotorMode.BRAKE:
            # Мощность, рассеиваемая в тормозе (пропорциональна моменту и оборотам)
            power_loss = self.dyno_heat_factor * \
                abs(cmd.target_torque) * self.engine_rpm
        else:
            power_loss = 0.0

        # Температура электродвигателя
        dyno_cool = self.natural_cooling * \
            (self.dyno_motor_temp - self._ambient)
        dyno_fan_cool = self.fan_cooling_rate * \
            (self.dyno_motor_temp - self._ambient) if cmd.dyno_motor_fan else 0.0
        self.dyno_motor_temp += (power_loss - dyno_cool - dyno_fan_cool) * dt

        # Температура тормозного резистора (принимает 90% энергии торможения)
        resistor_heat = power_loss * 0.9
        res_cool = self.natural_cooling * (self.resistor_temp - self._ambient)
        res_fan_cool = self.fan_cooling_rate * \
            (self.resistor_temp - self._ambient) if cmd.resistor_fan else 0.0
        self.resistor_temp += (resistor_heat - res_cool - res_fan_cool) * dt
