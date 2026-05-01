"""
Модуль history_window.py — окно истории испытаний.

Назначение:
  - Отображает таблицу всех завершённых сессий, загружая данные из SessionHistory.
  - Позволяет оператору просмотреть любой из ранее сгенерированных отчётов,
    открывая HTML-файл в системном браузере.
  - Предоставляет кнопку обновления списка.
  - Запускается как независимое Toplevel-окно из главного меню.

Зависимости:
  - tkinter (стандартная библиотека).
  - session_history.SessionHistory – для доступа к индексному файлу.
  - webbrowser – для открытия URL/файлов в браузере.
"""

import tkinter as tk
from tkinter import ttk, messagebox
import os
import webbrowser
from session_history import SessionHistory


class HistoryWindow(tk.Toplevel):
    """Окно просмотра истории завершённых испытаний."""

    def __init__(self, parent, history: SessionHistory):
        """
        Параметры:
            parent  – родительское окно (обычно MainWindow).
            history – экземпляр SessionHistory, управляющий индексом испытаний.
        """
        super().__init__(parent)
        self.title("История испытаний")
        self.geometry("1100x400")
        self.history = history

        # ---------- Таблица (Treeview) ----------
        columns = ("date", "operator", "mode", "duration", "result", "report")
        self.tree = ttk.Treeview(
            self, columns=columns, show="headings", selectmode="browse")

        # Заголовки столбцов
        self.tree.heading("date", text="Дата начала")
        self.tree.heading("operator", text="Оператор")
        self.tree.heading("mode", text="Режим")
        self.tree.heading("duration", text="Длит. (с)")
        self.tree.heading("result", text="Результат")
        self.tree.heading("report", text="Файл отчёта")

        # Ширина столбцов
        self.tree.column("date", width=140)
        self.tree.column("operator", width=100)
        self.tree.column("mode", width=180)
        self.tree.column("duration", width=80)
        self.tree.column("result", width=100)
        self.tree.column("report", width=300)

        self.tree.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # ---------- Панель кнопок ----------
        btn_frame = ttk.Frame(self)
        btn_frame.pack(fill=tk.X, padx=5, pady=5)

        ttk.Button(btn_frame, text="Открыть отчёт",
                   command=self.open_report).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Обновить",
                   command=self.refresh).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Закрыть", command=self.destroy).pack(
            side=tk.RIGHT, padx=5)

        # Заполнение таблицы
        self.refresh()

    def refresh(self):
        """
        Очищает таблицу и заново загружает все записи из индекса истории.
        Вызывается при открытии окна и по кнопке «Обновить».
        """
        # Удаляем все строки
        for row in self.tree.get_children():
            self.tree.delete(row)

        records = self.history.load_all()
        for rec in records:
            # Преобразование метки времени в читаемую дату
            start_ts = rec.get("start_time", "")
            if isinstance(start_ts, (int, float)):
                import datetime
                dt = datetime.datetime.fromtimestamp(start_ts)
                date_str = dt.strftime("%Y-%m-%d %H:%M")
            else:
                date_str = str(start_ts)

            self.tree.insert("", tk.END, values=(
                date_str,
                rec.get("operator", ""),
                rec.get("mode", ""),
                rec.get("duration", ""),
                rec.get("final_state", ""),
                rec.get("report_file", "")
            ))

    def open_report(self):
        """
        Открывает выбранный отчёт в системном браузере.
        Если файл не существует, выводит сообщение об ошибке.
        """
        sel = self.tree.selection()
        if not sel:
            messagebox.showwarning("История", "Выберите испытание в таблице")
            return

        item = self.tree.item(sel[0])
        report_file = item["values"][5]  # шестой столбец — путь к файлу отчёта

        if report_file and os.path.isfile(report_file):
            webbrowser.open(f"file://{os.path.abspath(report_file)}")
        else:
            messagebox.showerror(
                "Ошибка", f"Файл отчёта не найден:\n{report_file}")
