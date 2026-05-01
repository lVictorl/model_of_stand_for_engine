"""
Модуль sensor_simulator.py — симулятор реальных датчиков.

Назначение:
  - Считывает «истинные» физические величины из EngineModel.
  - Добавляет гауссов шум, соответствующий характеристикам реальных приборов.
  - Эмулирует неисправности: обрыв, короткое замыкание, уход диапазона.
  - Передаёт результирующие данные в виде SensorData с маской неисправностей.

Все датчики считаются идеальными по линейности и дрейфу, но с аддитивным шумом.
Модель АЦП не вводится, так как в реальной системе преобразование выполняется
внешними преобразователями в 4–20 мА / 0–10 В, а контроллер получает уже
инженерные значения.
"""

import random
import math
from datatypes import SensorData, SensorFaultType
from engine_model import EngineModel


class SensorSimulator:
    """
    Преобразует истинные показания модели в зашумлённые или дефектные данные,
    имитируя поведение реальных датчиков.

    Индексы датчиков (соответствуют битам fault_mask):
        0 – Обороты двигателя
        1 – Крутящий момент
        2 – Температура ДВС
        3 – Давление (все три канала объединены в обобщённый индекс давления
            для целей отказа; в расширенной версии можно разнести)
        4 – Температура электродвигателя стенда
        5 – Температура тормозного резистора
    """

    def __init__(self, model: EngineModel, seed: int = 42):
        """
        Параметры:
            model – ссылка на экземпляр EngineModel.
            seed  – начальное значение ГСЧ для воспроизводимости шума.
        """
        self.model = model
        self.rng = random.Random(seed)

        # -----------------------------------------------------------------
        # Среднеквадратичные отклонения шума (соответствуют классам точности)
        # -----------------------------------------------------------------
        self.noise_rpm = 5.0              # об/мин
        self.noise_torque = 0.5           # Н·м
        self.noise_temp = 0.3             # °C
        self.noise_pressure = 0.02        # бар
        self.noise_level = 0.1            # %

        # -----------------------------------------------------------------
        # Словарь активных неисправностей: ключ – индекс датчика,
        # значение – тип неисправности (SensorFaultType)
        # -----------------------------------------------------------------
        self.active_faults: dict[int, SensorFaultType] = {}

    def set_fault(self, sensor_index: int, fault_type: SensorFaultType):
        """Включает заданный тип неисправности для датчика sensor_index (0..5)."""
        if 0 <= sensor_index <= 5:
            self.active_faults[sensor_index] = fault_type

    def clear_fault(self, sensor_index: int):
        """Снимает неисправность с датчика sensor_index."""
        self.active_faults.pop(sensor_index, None)

    def clear_all_faults(self):
        """Сбрасывает все неисправности."""
        self.active_faults.clear()

    def read(self) -> SensorData:
        """
        Главный метод, вызываемый на каждом шаге телеметрии.
        Возвращает структуру SensorData с добавленным шумом и маской неисправностей.
        """
        s = self.model.state   # истинные значения

        # Вспомогательная функция для применения шума и отказа
        def process_channel(index: int, true_value: float, noise_std: float):
            """
            Возвращает кортеж (измеренное_значение, бит_маски).
            Если датчик исправен, добавляется гауссов шум.
            Если есть отказ, значение искажается согласно типу отказа.
            """
            fault = self.active_faults.get(index)
            if fault is None:
                # Нормальный режим – гауссов шум
                measured = true_value + self.rng.gauss(0.0, noise_std)
                return measured, 0
            elif fault == SensorFaultType.OPEN_CIRCUIT:
                # Обрыв – значение NaN (не число)
                return float('nan'), (1 << index)
            elif fault == SensorFaultType.SHORT_CIRCUIT:
                # Короткое замыкание – экстремально высокое значение
                return 1e6, (1 << index)
            elif fault == SensorFaultType.OUT_OF_RANGE:
                # Уход за пределы калибровки – искажённое значение
                distorted = true_value * 10.0 + 500.0
                return distorted, (1 << index)
            else:
                # Неизвестный тип – возвращаем как есть без маски
                return true_value, 0

        # Обработка всех каналов
        rpm_val, mask0 = process_channel(0, s.engine_rpm, self.noise_rpm)
        torque_val, mask1 = process_channel(1, s.torque, self.noise_torque)
        temp_eng_val, mask2 = process_channel(
            2, s.engine_temp, self.noise_temp)
        oil_press_val, mask3a = process_channel(
            3, s.oil_pressure, self.noise_pressure)
        fuel_press_val, mask3b = process_channel(
            3, s.fuel_pressure, self.noise_pressure)
        boost_press_val, mask3c = process_channel(
            3, s.boost_pressure, self.noise_pressure)
        dyno_temp_val, mask4 = process_channel(
            4, s.dyno_motor_temp, self.noise_temp)
        res_temp_val, mask5 = process_channel(
            5, s.resistor_temp, self.noise_temp)

        # Уровни – индивидуальные каналы с малым шумом, также могут быть отказы
        oil_level_val = s.oil_level + self.rng.gauss(0.0, self.noise_level)
        fuel_level_val = s.fuel_level + self.rng.gauss(0.0, self.noise_level)
        # Для уровней отказы пока не моделируются, но можно расширить

        # Сборка общей маски неисправностей
        fault_mask = mask0 | mask1 | mask2 | mask3a | mask3b | mask3c | mask4 | mask5

        return SensorData(
            timestamp=s.timestamp,
            engine_rpm=rpm_val,
            torque=torque_val,
            engine_temp=temp_eng_val,
            oil_pressure=oil_press_val,
            fuel_pressure=fuel_press_val,
            boost_pressure=boost_press_val,
            dyno_motor_temp=dyno_temp_val,
            resistor_temp=res_temp_val,
            oil_level=oil_level_val,
            fuel_level=fuel_level_val,
            fault_mask=fault_mask
        )
