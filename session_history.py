"""
Модуль session_history.py — ведение истории завершённых испытаний.

Назначение:
  - Хранить в файле (JSON) список метаинформации о каждой завершённой сессии.
  - Обеспечивать добавление новых записей и чтение всей истории.
  - Использоваться GUI для отображения таблицы прошлых испытаний и открытия отчётов.

Индексный файл: logs/session_index.json.
"""

import json
import os
from datatypes import SessionInfo


class SessionHistory:
    """Управление историей испытаний."""

    def __init__(self, base_dir: str = "logs", index_filename: str = "session_index.json"):
        self.base_dir = base_dir
        self.index_path = os.path.join(base_dir, index_filename)
        # Создаём пустой индекс при первом запуске
        self._ensure_index()

    def _ensure_index(self):
        """Если индексного файла нет, создаёт его с пустым списком."""
        if not os.path.exists(self.index_path):
            os.makedirs(os.path.dirname(self.index_path), exist_ok=True)
            with open(self.index_path, 'w', encoding='utf-8') as f:
                json.dump([], f, ensure_ascii=False, indent=2)

    def add_entry(self, session: SessionInfo, report_path: str):
        """
        Добавляет запись о завершённой сессии.

        Параметры:
            session     – объект SessionInfo с основными параметрами.
            report_path – путь к сгенерированному HTML-отчёту.
        """
        entry = {
            "start_time": session.start_time,
            "end_time": session.end_time,
            "operator": session.operator,
            "mode": session.mode.display_name,
            "duration": session.duration,
            "warmup_duration": session.warmup_duration,
            "target": session.target,
            "limits": {
                "max_engine_temp": session.limits.max_engine_temp,
                "min_oil_pressure": session.limits.min_oil_pressure,
                "max_oil_pressure": session.limits.max_oil_pressure,
                "min_fuel_pressure": session.limits.min_fuel_pressure,
                "max_fuel_pressure": session.limits.max_fuel_pressure,
                "max_boost_pressure": session.limits.max_boost_pressure,
                "max_engine_rpm": session.limits.max_engine_rpm,
                "max_dyno_motor_temp": session.limits.max_dyno_motor_temp,
                "max_resistor_temp": session.limits.max_resistor_temp
            },
            "final_state": session.final_state.name,
            "csv_file": session.csv_filename,
            "report_file": report_path
        }
        records = self.load_all()
        records.append(entry)
        with open(self.index_path, 'w', encoding='utf-8') as f:
            json.dump(records, f, ensure_ascii=False, indent=2)

    def load_all(self) -> list:
        """Загружает и возвращает список всех записей из индекса."""
        if not os.path.exists(self.index_path):
            return []
        with open(self.index_path, 'r', encoding='utf-8') as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return []
