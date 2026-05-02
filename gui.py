"""
Модуль gui.py — графический интерфейс оператора.

Содержит:
  - MainWindow (Tk) — главное окно SCADA-системы, включающее:
      * панель управления с выбором режима, параметрами этапа и критическими уставками,
      * текущие числовые значения всех датчиков,
      * два графика (обороты и температура) с автоматическим обновлением,
      * журнал событий (аварии и предупреждения),
      * индикатор состояния системы и связи с контроллером.
  - ActuatorWindow (Toplevel) — окно состояния исполнительных механизмов.
  - Вспомогательный класс Tooltip для всплывающих подсказок.

Логика обновления:
  - Все данные поступают из очереди telemetry_queue, куда их помещает поток опроса Modbus.
  - Метод _update_gui вызывается каждые 50 мс через Tk.after, забирает все накопившиеся
    пакеты телеметрии и обновляет виджеты.
  - Блокировка/разблокировка элементов управления зависит от текущего состояния процесса
    (реализована в методе _update_ui_state).

Для графиков используется matplotlib с бэкендом TkAgg.
"""
from __future__ import annotations
import tkinter as tk
from tkinter import ttk, messagebox
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from collections import deque
import time
import queue
import math
from datatypes import (
    MCUTelemetry, BreakInMode, BreakInState, DynoMotorMode, CriticalLimits,
    SensorData, SessionInfo
)
from controller import HighLevelController
from data_logger import DataLogger
from reporter import Reporter
from session_history import SessionHistory
from history_window import HistoryWindow
from fault_injection import FaultInjectionDialog


# ============================================================================
# Вспомогательный класс: Tooltip
# ============================================================================
class Tooltip:
    """
    Всплывающая подсказка, появляющаяся при наведении курсора на виджет.
    Используется для пояснения назначения полей и кнопок.
    """

    def __init__(self, widget, text: str):
        self.widget = widget
        self.text = text
        self.tip_window = None
        widget.bind('<Enter>', self._enter)
        widget.bind('<Leave>', self._leave)

    def _enter(self, event=None):
        """Показать подсказку рядом с виджетом."""
        x = self.widget.winfo_rootx() + 25
        y = self.widget.winfo_rooty() + 25
        self.tip_window = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        label = tk.Label(tw, text=self.text, justify=tk.LEFT,
                         background="#ffffe0", relief=tk.SOLID, borderwidth=1,
                         font=("tahoma", "8", "normal"))
        label.pack(ipadx=1)

    def _leave(self, event=None):
        """Скрыть подсказку."""
        if self.tip_window:
            self.tip_window.destroy()
            self.tip_window = None


# ============================================================================
# Главное окно
# ============================================================================
class MainWindow(tk.Tk):
    """Основной интерфейс оператора испытательного стенда."""

    def __init__(self,
                 controller: HighLevelController,
                 telemetry_queue: queue.Queue,
                 data_logger: DataLogger,
                 history: SessionHistory):
        super().__init__()
        self.controller = controller
        self.telemetry_queue = telemetry_queue
        self.data_logger = data_logger
        self.history = history
        self.event_log = []

        self.title("Испытательный стенд ДВС - SCADA")
        self.geometry("1500x900")
        self.configure(bg='#f0f0f0')

        # Переменные сессии
        self.session_info: SessionInfo = None
        self.manual_throttle_enabled = False

        # Построение интерфейса
        self._build_menu()
        self._build_control_panel()
        self._build_sensor_labels()
        self._build_graphs()
        self._build_log()

        # Запуск периодического обновления GUI
        self.after(50, self._update_gui)

    # ------------------------------------------------------------------------
    # Меню
    # ------------------------------------------------------------------------
    def _build_menu(self):
        menubar = tk.Menu(self)
        self.config(menu=menubar)

        view_menu = tk.Menu(menubar, tearoff=0)
        view_menu.add_command(label="История испытаний",
                              command=self.open_history)
        view_menu.add_command(label="Инжектор отказов",
                              command=self.open_fault_injector)
        view_menu.add_separator()
        view_menu.add_command(label="Выход", command=self.quit)
        menubar.add_cascade(label="Файл", menu=view_menu)

    # ------------------------------------------------------------------------
    # Панель управления (левая колонка)
    # ------------------------------------------------------------------------
    def _build_control_panel(self):
        panel = ttk.LabelFrame(self, text="Панель управления", padding=10)
        panel.pack(side=tk.LEFT, fill=tk.Y, padx=5, pady=5)

        # --- Режим обкатки ---
        ttk.Label(panel, text="Режим обкатки:").pack(anchor=tk.W)
        self.mode_var = tk.StringVar(value=BreakInMode.COLD.display_name)
        mode_names = [m.display_name for m in BreakInMode]
        self.mode_combo = ttk.Combobox(panel, textvariable=self.mode_var,
                                       values=mode_names, state="readonly")
        self.mode_combo.pack(fill=tk.X, pady=2)
        Tooltip(self.mode_combo, "Выберите технологический режим обкатки.")

        # --- Параметры этапа ---
        param_frame = ttk.LabelFrame(panel, text="Параметры этапа", padding=5)
        param_frame.pack(fill=tk.X, pady=5)

        ttk.Label(param_frame, text="Длительность (с):").pack(anchor=tk.W)
        self.duration_entry = ttk.Entry(param_frame)
        self.duration_entry.insert(0, "30")
        self.duration_entry.pack(fill=tk.X, pady=1)
        Tooltip(self.duration_entry,
                "Общая длительность основного этапа обкатки в секундах.")

        ttk.Label(param_frame, text="Прогрев (с):").pack(anchor=tk.W)
        self.warmup_entry = ttk.Entry(param_frame)
        self.warmup_entry.insert(0, "5")
        self.warmup_entry.pack(fill=tk.X, pady=1)
        Tooltip(self.warmup_entry,
                "Длительность прогрева перед горячей обкаткой (только для горячих режимов).")

        ttk.Label(param_frame, text="Целевое значение:").pack(anchor=tk.W)
        self.target_entry = ttk.Entry(param_frame)
        self.target_entry.insert(0, "1500")
        self.target_entry.pack(fill=tk.X, pady=1)
        Tooltip(self.target_entry,
                "Для холодной и горячей без нагрузки — частота вращения (об/мин).\n"
                "Для горячей с нагрузкой — крутящий момент (Н·м).")

        # --- Ручной дроссель ---
        throttle_frame = ttk.LabelFrame(
            panel, text="Дроссельная заслонка", padding=5)
        throttle_frame.pack(fill=tk.X, pady=5)
        self.manual_throttle_var = tk.BooleanVar(value=False)
        self.manual_throttle_cb = ttk.Checkbutton(
            throttle_frame, text="Ручное управление",
            variable=self.manual_throttle_var,
            command=self._on_manual_throttle_toggle
        )
        self.manual_throttle_cb.pack(anchor=tk.W)
        self.throttle_scale = ttk.Scale(throttle_frame, from_=0, to=100,
                                        orient=tk.HORIZONTAL, command=self._on_throttle_scale)
        self.throttle_scale.set(0)
        self.throttle_scale.pack(fill=tk.X, pady=5)
        Tooltip(self.throttle_scale,
                "Прямое управление дросселем (0-100%).\nАктивно только при включённом ручном режиме.")

        # --- Кнопки управления процессом ---
        btn_frame = ttk.Frame(panel)
        btn_frame.pack(fill=tk.X, pady=10)

        self.start_btn = ttk.Button(
            btn_frame, text="▶ СТАРТ", command=self._start)
        self.start_btn.pack(fill=tk.X, pady=2)
        Tooltip(self.start_btn, "Запустить обкатку с заданными параметрами.")

        self.stop_btn = ttk.Button(
            btn_frame, text="⏹ СТОП", command=self._stop)
        self.stop_btn.pack(fill=tk.X, pady=2)
        Tooltip(self.stop_btn, "Остановить обкатку (плавный останов).")

        self.next_btn = ttk.Button(
            btn_frame, text="⏭ Следующий этап", command=self._next_stage)
        self.next_btn.pack(fill=tk.X, pady=2)
        Tooltip(self.next_btn,
                "Принудительно завершить текущий этап и перейти к следующему.")

        self.emergency_btn = ttk.Button(
            btn_frame, text="⚠ АВАРИЙНЫЙ СТОП", command=self._emergency_stop)
        self.emergency_btn.pack(fill=tk.X, pady=2)
        Tooltip(self.emergency_btn,
                "Немедленный аварийный останов с фиксацией события.")

        self.reset_emergency_btn = ttk.Button(btn_frame, text="Сброс аварии", state=tk.DISABLED,
                                              command=self._reset_emergency)
        self.reset_emergency_btn.pack(fill=tk.X, pady=2)
        Tooltip(self.reset_emergency_btn,
                "Вернуть систему в состояние ожидания после аварии.")

        # --- Индикатор состояния ---
        self.state_label = tk.Label(panel, text="Состояние: Остановлен",
                                    font=("Arial", 11, "bold"), bg="white", relief=tk.SUNKEN)
        self.state_label.pack(fill=tk.X, pady=5)

        # --- Критические уставки ---
        limits_frame = ttk.LabelFrame(
            panel, text="Критические пределы", padding=5)
        limits_frame.pack(fill=tk.X, pady=5)

        self.limit_entries = {}
        fields = [
            ("max_engine_temp", "Макс. темп. ДВС (°C)", "95"),
            ("min_oil_pressure", "Мин. давление масла (бар)", "0.8"),
            ("max_oil_pressure", "Макс. давление масла (бар)", "6.0"),
            ("min_fuel_pressure", "Мин. давление топлива (бар)", "2.0"),
            ("max_fuel_pressure", "Макс. давление топлива (бар)", "5.0"),
            ("max_boost_pressure", "Макс. давление наддува (бар)", "2.5"),
            ("max_engine_rpm", "Макс. обороты (об/мин)", "4000"),
            ("max_dyno_motor_temp", "Макс. темп. ЭД (°C)", "150"),
            ("max_resistor_temp", "Макс. темп. резистора (°C)", "200")
        ]
        for key, desc, default in fields:
            ttk.Label(limits_frame, text=desc).pack(anchor=tk.W)
            entry = ttk.Entry(limits_frame)
            entry.insert(0, default)
            entry.pack(fill=tk.X, pady=1)
            self.limit_entries[key] = entry
            Tooltip(entry, f"Критическое значение: {desc}")

    # ------------------------------------------------------------------------
    # Текущие показания датчиков
    # ------------------------------------------------------------------------
    def _build_sensor_labels(self):
        frame = ttk.LabelFrame(
            self, text="Текущие показания датчиков", padding=10)
        frame.pack(side=tk.TOP, fill=tk.X, padx=5, pady=5)

        self.sensor_labels = {}
        params = [
            ("Обороты", "engine_rpm", "об/мин"),
            ("Момент", "torque", "Н·м"),
            ("Темп. ДВС", "engine_temp", "°C"),
            ("Давл. масла", "oil_pressure", "бар"),
            ("Давл. топлива", "fuel_pressure", "бар"),
            ("Наддув", "boost_pressure", "бар"),
            ("Темп. ЭД", "dyno_motor_temp", "°C"),
            ("Темп. резистора", "resistor_temp", "°C"),
            ("Уровень масла", "oil_level", "%"),
            ("Уровень топлива", "fuel_level", "%")
        ]
        for text, key, unit in params:
            subframe = ttk.Frame(frame)
            subframe.pack(side=tk.LEFT, padx=10, pady=2)
            ttk.Label(subframe, text=f"{text}:").pack(anchor=tk.W)
            lbl = ttk.Label(subframe, text="--",
                            font=("Consolas", 12, "bold"), width=10)
            lbl.pack(anchor=tk.W)
            ttk.Label(subframe, text=unit, foreground="gray").pack(anchor=tk.W)
            self.sensor_labels[key] = lbl

    # ------------------------------------------------------------------------
    # Графики
    # ------------------------------------------------------------------------
    def _build_graphs(self):
        graph_frame = ttk.Frame(self)
        graph_frame.pack(side=tk.RIGHT, expand=True,
                         fill=tk.BOTH, padx=5, pady=5)

        self.fig, (self.ax1, self.ax2) = plt.subplots(2, 1, figsize=(8, 5))
        self.fig.tight_layout(pad=3.0)

        self.line_rpm, = self.ax1.plot([], [], 'b-', label='Обороты (RPM)')
        self.ax1.set_ylabel('об/мин')
        self.ax1.legend(loc='upper right')
        self.ax1.grid(True)

        self.line_temp, = self.ax2.plot([], [], 'r-', label='Темп. ДВС (°C)')
        self.ax2.set_ylabel('°C')
        self.ax2.set_xlabel('Время (с)')
        self.ax2.legend(loc='upper right')
        self.ax2.grid(True)

        self.canvas = FigureCanvasTkAgg(self.fig, master=graph_frame)
        self.canvas.draw()
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

        # Буферы для графиков (последние 300 точек)
        self.max_graph_points = 300
        self.graph_time = deque(maxlen=self.max_graph_points)
        self.graph_rpm = deque(maxlen=self.max_graph_points)
        self.graph_temp = deque(maxlen=self.max_graph_points)

    # ------------------------------------------------------------------------
    # Журнал событий
    # ------------------------------------------------------------------------
    def _build_log(self):
        log_frame = ttk.LabelFrame(self, text="Журнал событий", padding=5)
        log_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=5, pady=5)
        self.log_text = tk.Text(log_frame, height=6,
                                state=tk.DISABLED, wrap=tk.WORD)
        self.log_text.pack(fill=tk.X)
        scrollbar = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.config(yscrollcommand=scrollbar.set)

    # ------------------------------------------------------------------------
    # Обработчики кнопок
    # ------------------------------------------------------------------------
    def _start(self):
        """Считывает параметры из GUI, формирует команду и запускает обкатку."""
        # Сопоставление отображаемого имени режима с Enum
        mode_name = self.mode_var.get()
        mode = next(m for m in BreakInMode if m.display_name == mode_name)

        try:
            duration = float(self.duration_entry.get())
            warmup = float(self.warmup_entry.get()
                           ) if mode != BreakInMode.COLD else 0.0
            target = float(self.target_entry.get())
        except ValueError:
            messagebox.showerror(
                "Ошибка", "Некорректные числовые параметры (длительность, прогрев, цель).")
            return

        # Сбор критических пределов
        try:
            limits = CriticalLimits(
                max_engine_temp=float(
                    self.limit_entries["max_engine_temp"].get()),
                min_oil_pressure=float(
                    self.limit_entries["min_oil_pressure"].get()),
                max_oil_pressure=float(
                    self.limit_entries["max_oil_pressure"].get()),
                min_fuel_pressure=float(
                    self.limit_entries["min_fuel_pressure"].get()),
                max_fuel_pressure=float(
                    self.limit_entries["max_fuel_pressure"].get()),
                max_boost_pressure=float(
                    self.limit_entries["max_boost_pressure"].get()),
                max_engine_rpm=float(
                    self.limit_entries["max_engine_rpm"].get()),
                max_dyno_motor_temp=float(
                    self.limit_entries["max_dyno_motor_temp"].get()),
                max_resistor_temp=float(
                    self.limit_entries["max_resistor_temp"].get())
            )
        except ValueError:
            messagebox.showerror(
                "Ошибка", "Некорректные числовые значения критических пределов.")
            return

        # Создание информации о сессии
        self.session_info = SessionInfo(
            operator="Оператор",  # можно добавить поле в GUI
            mode=mode,
            duration=duration,
            warmup_duration=warmup,
            target=target,
            limits=limits,
            start_time=time.time()
        )

        # Открываем логгер
        filename = f"test_{time.strftime('%Y%m%d_%H%M%S')}.csv"
        self.data_logger.start_session(filename, self.session_info)

        # Отправляем команду через контроллер
        try:
            self.controller.start(mode, duration, target, limits, warmup)
        except ConnectionError as e:
            messagebox.showerror("Ошибка связи", str(e))
            self.data_logger.close()
        except ValueError as e:
            messagebox.showerror("Ошибка параметров", str(e))
            self.data_logger.close()

    def _stop(self):
        try:
            self.controller.stop()
        except ConnectionError as e:
            messagebox.showerror("Ошибка связи", str(e))

    def _emergency_stop(self):
        try:
            self.controller.emergency_stop()
        except ConnectionError as e:
            messagebox.showerror("Ошибка связи", str(e))

    def _next_stage(self):
        try:
            self.controller.next_stage()
        except ConnectionError as e:
            messagebox.showerror("Ошибка связи", str(e))

    def _reset_emergency(self):
        try:
            self.controller.reset_emergency()
        except ConnectionError as e:
            messagebox.showerror("Ошибка связи", str(e))

    def open_history(self):
        HistoryWindow(self, self.history)

    def open_fault_injector(self):
        FaultInjectionDialog(self, self.controller)

    # ------------------------------------------------------------------------
    # Ручное управление дросселем
    # ------------------------------------------------------------------------
    def _on_manual_throttle_toggle(self):
        manual = self.manual_throttle_var.get()
        if not manual:
            # Возврат в автоматический режим
            try:
                self.controller.set_throttle_manual(0.0, False)
            except ConnectionError as e:
                messagebox.showerror("Ошибка связи", str(e))

    def _on_throttle_scale(self, value):
        if self.manual_throttle_var.get():
            try:
                self.controller.set_throttle_manual(float(value), True)
            except ConnectionError as e:
                messagebox.showerror("Ошибка связи", str(e))

    # ------------------------------------------------------------------------
    # Главный цикл обновления GUI
    # ------------------------------------------------------------------------
    def _update_gui(self):
        """Забирает телеметрию из очереди и обновляет все элементы GUI."""
        try:
            while True:
                tele = self.telemetry_queue.get_nowait()
                self._process_telemetry(tele)
        except queue.Empty:
            pass
        self.after(50, self._update_gui)

    def _process_telemetry(self, tele: MCUTelemetry):
        """Обновляет виджеты на основе полученного пакета телеметрии."""
        s = tele.sensors

        # --- Числовые метки датчиков ---
        self._update_sensor_label("engine_rpm", s.engine_rpm, "об/мин")
        self._update_sensor_label("torque", s.torque, "Н·м")
        self._update_sensor_label("engine_temp", s.engine_temp, "°C")
        self._update_sensor_label("oil_pressure", s.oil_pressure, "бар")
        self._update_sensor_label("fuel_pressure", s.fuel_pressure, "бар")
        self._update_sensor_label("boost_pressure", s.boost_pressure, "бар")
        self._update_sensor_label("dyno_motor_temp", s.dyno_motor_temp, "°C")
        self._update_sensor_label("resistor_temp", s.resistor_temp, "°C")
        self._update_sensor_label("oil_level", s.oil_level, "%")
        self._update_sensor_label("fuel_level", s.fuel_level, "%")

        # --- Графики (обороты, температура) ---
        now = time.monotonic()
        self.graph_time.append(now)
        self.graph_rpm.append(s.engine_rpm)
        self.graph_temp.append(s.engine_temp)

        self.line_rpm.set_data(self.graph_time, self.graph_rpm)
        self.line_temp.set_data(self.graph_time, self.graph_temp)
        self.ax1.relim()
        self.ax1.autoscale_view()
        self.ax2.relim()
        self.ax2.autoscale_view()
        self.canvas.draw_idle()

        # --- Индикатор состояния ---
        state_text = f"Состояние: {tele.state.name} ({tele.mode.display_name})"
        self.state_label.config(text=state_text)
        if tele.state == BreakInState.EMERGENCY:
            self.state_label.config(bg="red", fg="white")
        elif tele.state == BreakInState.IDLE:
            self.state_label.config(bg="white", fg="black")
        else:
            self.state_label.config(bg="green", fg="white")

        # --- Блокировка элементов управления ---
        self._update_ui_state(tele)

        # --- Журнал ошибок и предупреждений ---
        if tele.errors or tele.warnings:
            ts = time.strftime("%H:%M:%S")
            self.log_text.config(state=tk.NORMAL)
            for err in tele.errors:
                self.log_text.insert(tk.END, f"[{ts}] АВАРИЯ: {err}\n")
            for warn in tele.warnings:
                self.log_text.insert(
                    tk.END, f"[{ts}] ПРЕДУПРЕЖДЕНИЕ: {warn}\n")
            self.log_text.see(tk.END)
            self.log_text.config(state=tk.DISABLED)

            # Запоминаем события для отчёта
            for err in tele.errors:
                self.event_log.append((ts, "АВАРИЯ", err))
            for warn in tele.warnings:
                self.event_log.append((ts, "ПРЕДУПРЕЖДЕНИЕ", warn))

        if hasattr(self, 'actuator_window') and self.actuator_window and self.actuator_window.winfo_exists():
            self.actuator_window.update_display(tele)

        # --- Логирование в CSV ---
        self.data_logger.log(tele)

        # --- Завершение сессии ---
        if tele.state in (BreakInState.STOPPED, BreakInState.EMERGENCY) \
                and self.session_info and not self.session_info.end_time:
            self.session_info.end_time = time.time()
            self.session_info.final_state = tele.state
            self.data_logger.close()

            # Генерация отчёта с журналом событий
            report_path = Reporter.generate_report(
                self.session_info, self.event_log)
            self.event_log.clear()

            if report_path:
                self.history.add_entry(self.session_info, report_path)
                messagebox.showinfo("Отчёт", f"Отчёт сохранён:\n{report_path}")
            self.session_info = None

    def _update_sensor_label(self, key, value, unit):
        """Обновляет одну числовую метку датчика с форматированием."""
        lbl = self.sensor_labels.get(key)
        if lbl is None:
            return
        if math.isnan(value):
            lbl.config(text="NaN", foreground="red")
        else:
            lbl.config(text=f"{value:.2f}", foreground="black")

    def _update_ui_state(self, tele: MCUTelemetry):
        """Блокирует/разблокирует элементы GUI в зависимости от состояния процесса."""
        is_idle = tele.state in (BreakInState.IDLE, BreakInState.STOPPED)
        is_running = tele.state not in (
            BreakInState.IDLE, BreakInState.STOPPED, BreakInState.EMERGENCY)
        is_emergency = tele.state == BreakInState.EMERGENCY
        is_hot = tele.mode != BreakInMode.COLD

        # Кнопки
        self._set_enabled(self.start_btn, is_idle)
        self._set_enabled(self.stop_btn, is_running)
        self._set_enabled(self.next_btn, is_running)
        self._set_enabled(self.emergency_btn, is_running)
        self._set_enabled(self.reset_emergency_btn, is_emergency)

        # Параметры
        self._set_enabled(self.mode_combo, is_idle)
        self._set_enabled(self.duration_entry, is_idle)
        self._set_enabled(self.warmup_entry, is_idle and is_hot)
        self._set_enabled(self.target_entry, is_idle)
        for entry in self.limit_entries.values():
            self._set_enabled(entry, is_idle)

        # Ручной дроссель
        self._set_enabled(self.throttle_scale,
                          is_hot and not is_idle and not is_emergency)
        self._set_enabled(self.manual_throttle_cb,
                          is_hot and not is_idle and not is_emergency)

    @staticmethod
    def _set_enabled(widget, enabled: bool):
        """Активирует или деактивирует виджет (Entry, Combobox, Button, Scale)."""
        try:
            if isinstance(widget, tk.Entry):
                widget.configure(state=tk.NORMAL if enabled else tk.DISABLED)
            elif isinstance(widget, ttk.Combobox):
                widget.configure(state='readonly' if enabled else tk.DISABLED)
            elif isinstance(widget, (tk.Button, ttk.Button)):
                widget.configure(state=tk.NORMAL if enabled else tk.DISABLED)
            elif isinstance(widget, ttk.Scale):
                widget.configure(state=tk.NORMAL if enabled else tk.DISABLED)
            elif isinstance(widget, ttk.Checkbutton):
                widget.configure(state=tk.NORMAL if enabled else tk.DISABLED)
        except:
            pass

    def set_actuator_window(self, aw: ActuatorWindow):
        self.actuator_window = aw


# ============================================================================
# Окно актуаторов
# ============================================================================
class ActuatorWindow(tk.Toplevel):
    """Окно отображения состояния исполнительных механизмов."""

    def __init__(self, parent, driver=None):
        super().__init__(parent)
        self.title("Состояние актуаторов")
        self.geometry("400x300")
        self.driver = driver

        # Метки для каждого механизма
        self.throttle_label = ttk.Label(
            self, text="Заслонка: 0.0%", font=("Arial", 11))
        self.throttle_label.pack(pady=5)
        self.dyno_label = ttk.Label(
            self, text="ЭД: Прокрутка, 0 об/мин", font=("Arial", 11))
        self.dyno_label.pack(pady=5)
        self.engine_fan_label = ttk.Label(
            self, text="Вент. ДВС: ВЫКЛ", font=("Arial", 11))
        self.engine_fan_label.pack(pady=5)
        self.dyno_fan_label = ttk.Label(
            self, text="Вент. ЭД: ВЫКЛ", font=("Arial", 11))
        self.dyno_fan_label.pack(pady=5)
        self.resistor_fan_label = ttk.Label(
            self, text="Вент. резистора: ВЫКЛ", font=("Arial", 11))
        self.resistor_fan_label.pack(pady=5)

        # Дополнительные метки для физических сигналов
        self.pwm_label = ttk.Label(
            self, text="ШИМ: 0/4095", font=("Arial", 10))
        self.pwm_label.pack(pady=5)
        self.voltage_label = ttk.Label(
            self, text="Напр. скорости: 0.00 В", font=("Arial", 10))
        self.voltage_label.pack(pady=5)
        self.current_label = ttk.Label(
            self, text="Ток момента: 4.00 мА", font=("Arial", 10))
        self.current_label.pack(pady=5)

    def destroy(self):
        # Сбросим ссылку в главном окне, если она есть
        if hasattr(self.master, 'actuator_window'):
            self.master.actuator_window = None
        super().destroy()

    def update_display(self, tele: MCUTelemetry):
        """Обновление всех меток по данным телеметрии."""
        fb = tele.actuator_feedback
        if fb:
            self.throttle_label.config(
                text=f"Заслонка: {fb.throttle_actual:.1f}%")
            if tele.dyno_mode == DynoMotorMode.SPIN:
                self.dyno_label.config(
                    text=f"ЭД: Прокрутка, {fb.dyno_speed_actual:.1f} об/мин")
            else:
                self.dyno_label.config(
                    text=f"ЭД: Торможение, {fb.dyno_torque_actual:.1f} Н·м")
            self.engine_fan_label.config(
                text=f"Вент. ДВС: {'ВКЛ' if fb.engine_fan_actual else 'ВЫКЛ'}")
            self.dyno_fan_label.config(
                text=f"Вент. ЭД: {'ВКЛ' if fb.dyno_motor_fan_actual else 'ВЫКЛ'}")
            self.resistor_fan_label.config(
                text=f"Вент. резистора: {'ВКЛ' if fb.resistor_fan_actual else 'ВЫКЛ'}")

        if self.driver:
            sig = self.driver.signals
            self.pwm_label.config(text=f"ШИМ: {sig.throttle_pwm_duty}/4095")
            self.voltage_label.config(
                text=f"Напр. скорости: {sig.dyno_speed_voltage:.2f} В")
            self.current_label.config(
                text=f"Ток момента: {sig.dyno_torque_current:.2f} мА")

    def _update_actuators(self):
        """Периодически обновляет информацию об актуаторах."""
        try:
            tele = self.telemetry_queue.get_nowait()
            self._display_telemetry(tele)
        except queue.Empty:
            pass
        self.after(100, self._update_actuators)

    def _display_telemetry(self, tele: MCUTelemetry):
        """Обновляет метки на основе телеметрии."""
        fb = tele.actuator_feedback if tele.actuator_feedback else None
        if fb:
            self.throttle_label.config(
                text=f"Заслонка: {fb.throttle_actual:.1f}%")
            if tele.dyno_mode == DynoMotorMode.SPIN:
                self.dyno_label.config(
                    text=f"ЭД: Прокрутка, {fb.dyno_speed_actual:.1f} об/мин")
            else:
                self.dyno_label.config(
                    text=f"ЭД: Торможение, {fb.dyno_torque_actual:.1f} Н·м")
            self.engine_fan_label.config(
                text=f"Вент. ДВС: {'ВКЛ' if fb.engine_fan_actual else 'ВЫКЛ'}")
            self.dyno_fan_label.config(
                text=f"Вент. ЭД: {'ВКЛ' if fb.dyno_motor_fan_actual else 'ВЫКЛ'}")
            self.resistor_fan_label.config(
                text=f"Вент. резистора: {'ВКЛ' if fb.resistor_fan_actual else 'ВЫКЛ'}")

        # Физические сигналы (если драйвер передан)
        if self.driver:
            sig = self.driver.signals
            self.pwm_label.config(text=f"ШИМ: {sig.throttle_pwm_duty}/4095")
            self.voltage_label.config(
                text=f"Напр. скорости: {sig.dyno_speed_voltage:.2f} В")
            self.current_label.config(
                text=f"Ток момента: {sig.dyno_torque_current:.2f} мА")
