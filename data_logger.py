"""
Модуль data_logger.py — журналирование телеметрии в CSV.

Назначение:
  - Сохранять все поступающие данные с датчиков на диск с меткой времени
    для последующего анализа и построения отчётов.
  - Гарантировать целостность данных при аварийном завершении программы
    за счёт периодического сброса буфера на диск (flush).
  - Обеспечивать минимальное влияние на производительность, записывая
    данные в фоновом потоке или непосредственно в момент поступления
    (в данной реализации — синхронно, но с буферизацией).

Формат файла: CSV (Comma-Separated Values) с заголовком.
Разделитель: запятая.
Кодировка: UTF-8.
"""

import csv
import os
from datatypes import MCUTelemetry, SessionInfo


class DataLogger:
    """
    Регистратор телеметрии.

    Использование:
        logger = DataLogger("logs")                     # указать базовую папку
        logger.start_session("test1.csv", session_info) # открыть сессию
        logger.log(telemetry)                           # вызывать на каждом шаге
        logger.close()                                  # закрыть в конце
    """

    def __init__(self, base_dir: str = "logs"):
        """
        Параметры:
            base_dir – каталог для сохранения CSV-файлов.
        """
        self.base_dir = base_dir
        # Создаём каталог, если его нет
        os.makedirs(self.base_dir, exist_ok=True)
        self.csv_file = None
        self.csv_writer = None
        self.session_info: SessionInfo = None

    def start_session(self, filename: str, session_info: SessionInfo):
        """
        Открывает новый CSV-файл и записывает строку заголовков.

        Параметры:
            filename      – имя файла (без пути), например "20240301_153000.csv".
            session_info  – метаинформация о сессии (будет сохранена в атрибуте).
        """
        filepath = os.path.join(self.base_dir, filename)
        # Открываем файл в текстовом режиме с newline='' (как требует модуль csv)
        self.csv_file = open(filepath, 'w', newline='', encoding='utf-8')
        self.csv_writer = csv.writer(self.csv_file)

        # Заголовки столбцов соответствуют полям SensorData
        headers = [
            'timestamp',
            'engine_rpm',
            'torque',
            'engine_temp',
            'oil_pressure',
            'fuel_pressure',
            'boost_pressure',
            'dyno_motor_temp',
            'resistor_temp',
            'oil_level',
            'fuel_level'
        ]
        self.csv_writer.writerow(headers)

        self.session_info = session_info
        self.session_info.csv_filename = filepath

    def log(self, telemetry: MCUTelemetry):
        """
        Записывает одну строку данных в CSV.

        Параметры:
            telemetry – объект MCUTelemetry, содержащий текущие показания.
        """
        if self.csv_writer is None:
            return  # сессия не начата

        s = telemetry.sensors
        # Записываем значения из SensorData
        self.csv_writer.writerow([
            s.timestamp,
            s.engine_rpm,
            s.torque,
            s.engine_temp,
            s.oil_pressure,
            s.fuel_pressure,
            s.boost_pressure,
            s.dyno_motor_temp,
            s.resistor_temp,
            s.oil_level,
            s.fuel_level
        ])

        # Периодически принудительно сбрасываем буфер ОС на диск.
        # Это защищает от потери данных при внезапном завершении.
        # Частота сброса — каждые 100 мс (при dt=0.02 примерно каждые 5 шагов),
        # но для простоты вызываем flush при каждом десятом вызове.
        # (В реальной системе можно сделать по таймеру.)
        if int(s.timestamp * 100) % 10 == 0:
            self.csv_file.flush()

    def close(self):
        """
        Закрывает CSV-файл и освобождает ресурсы.
        Должен быть вызван в конце сессии (нормальном или аварийном).
        """
        if self.csv_file:
            self.csv_file.flush()
            self.csv_file.close()
            self.csv_file = None
            self.csv_writer = None
