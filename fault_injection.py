"""
Модуль fault_injection.py — диалоговое окно инжекции отказов датчиков.

Назначение:
  - Предоставить оператору (или тестировщику) интерфейс для внесения неисправностей
    в виртуальные датчики.
  - Позволить выбирать конкретный датчик (по индексу) и тип отказа: обрыв,
    короткое замыкание, уход диапазона.
  - Отправлять команды inject_fault / clear_fault через HighLevelController.

Использует Tkinter (Toplevel).
"""

import tkinter as tk
from tkinter import ttk, messagebox
from datatypes import SensorFaultType
from controller import HighLevelController


class FaultInjectionDialog(tk.Toplevel):
    """
    Окно для ручного внесения и снятия неисправностей датчиков.
    """

    def __init__(self, parent, controller: HighLevelController):
        """
        Параметры:
            parent     – родительское окно (обычно MainWindow).
            controller – экземпляр HighLevelController для отправки команд.
        """
        super().__init__(parent)
        self.title("Инжектор отказов датчиков")
        self.geometry("400x200")
        self.controller = controller

        # Список датчиков (индексы 0..5)
        self.sensor_labels = [
            "Обороты (0)",
            "Момент (1)",
            "Темп. ДВС (2)",
            "Давление (3)",
            "Темп. ЭД (4)",
            "Темп. резистора (5)"
        ]
        # Типы неисправностей
        self.fault_types = [
            ("Обрыв", SensorFaultType.OPEN_CIRCUIT),
            ("Короткое замыкание", SensorFaultType.SHORT_CIRCUIT),
            ("Уход диапазона", SensorFaultType.OUT_OF_RANGE)
        ]

        # --- Элементы управления ---
        ttk.Label(self, text="Датчик:").grid(
            row=0, column=0, padx=10, pady=5, sticky=tk.W)
        self.sensor_var = tk.StringVar(value=self.sensor_labels[0])
        self.sensor_combo = ttk.Combobox(self, textvariable=self.sensor_var,
                                         values=self.sensor_labels, state="readonly", width=25)
        self.sensor_combo.grid(row=0, column=1, padx=10, pady=5)

        ttk.Label(self, text="Тип отказа:").grid(
            row=1, column=0, padx=10, pady=5, sticky=tk.W)
        self.fault_var = tk.StringVar(value=self.fault_types[0][0])
        self.fault_combo = ttk.Combobox(self, textvariable=self.fault_var,
                                        values=[ft[0]
                                                for ft in self.fault_types],
                                        state="readonly", width=25)
        self.fault_combo.grid(row=1, column=1, padx=10, pady=5)

        # Кнопки
        btn_frame = ttk.Frame(self)
        btn_frame.grid(row=2, column=0, columnspan=2, pady=20)

        ttk.Button(btn_frame, text="Внести отказ",
                   command=self._inject).pack(side=tk.LEFT, padx=10)
        ttk.Button(btn_frame, text="Снять отказ",
                   command=self._clear).pack(side=tk.LEFT, padx=10)
        ttk.Button(btn_frame, text="Закрыть", command=self.destroy).pack(
            side=tk.LEFT, padx=10)

    def _get_sensor_index(self) -> int:
        """Возвращает индекс выбранного датчика (0..5)."""
        return self.sensor_labels.index(self.sensor_var.get())

    def _get_fault_type(self) -> SensorFaultType:
        """Возвращает тип отказа, соответствующий выбранному пункту."""
        selected_name = self.fault_var.get()
        for name, ft in self.fault_types:
            if name == selected_name:
                return ft
        return SensorFaultType.NONE  # заглушка

    def _inject(self):
        """Обработчик кнопки 'Внести отказ'."""
        sensor_idx = self._get_sensor_index()
        fault_type = self._get_fault_type()
        try:
            self.controller.inject_fault(sensor_idx, fault_type)
            messagebox.showinfo(
                "Инжектор", f"Отказ внесён: {self.sensor_var.get()} -> {self.fault_var.get()}")
        except ConnectionError as e:
            messagebox.showerror("Ошибка связи", str(e))
        except ValueError as e:
            messagebox.showerror("Ошибка параметров", str(e))

    def _clear(self):
        """Обработчик кнопки 'Снять отказ'."""
        sensor_idx = self._get_sensor_index()
        try:
            self.controller.clear_fault(sensor_idx)
            messagebox.showinfo(
                "Инжектор", f"Отказ снят: {self.sensor_var.get()}")
        except ConnectionError as e:
            messagebox.showerror("Ошибка связи", str(e))
        except ValueError as e:
            messagebox.showerror("Ошибка параметров", str(e))
