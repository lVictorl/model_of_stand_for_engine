"""
Модуль reporter.py — автоматическое формирование отчёта об испытании.

Генерирует HTML-документ, содержащий:
  - общую информацию,
  - критические пределы,
  - фактические параметры (мин/макс/среднее) из CSV,
  - график изменения оборотов и температуры (PNG в формате base64),
  - журнал событий (аварии и предупреждения),
  - итоговую оценку.
"""

from datatypes import SessionInfo, BreakInState
import matplotlib.pyplot as plt
import csv
import os
import time
import base64
from io import BytesIO
import matplotlib
matplotlib.use('Agg')               # рендеринг без GUI


class Reporter:
    @staticmethod
    def generate_report(session: SessionInfo,
                        event_log: list = None) -> str:
        """
        Параметры:
            session    – метаданные завершённой сессии.
            event_log  – список кортежей (время_в_строке, тип, сообщение).

        Возвращает путь к созданному HTML-файлу.
        """
        csv_path = session.csv_filename
        if not os.path.exists(csv_path):
            return ""

        # Читаем CSV
        data = []
        with open(csv_path, 'r', encoding='utf-8') as f:
            reader = csv.reader(f)
            headers = next(reader)
            for row in reader:
                data.append([float(v) for v in row])

        if not data:
            return ""

        cols = list(zip(*data))
        # Статистика по каждому столбцу, кроме timestamp
        stats = {}
        for i, name in enumerate(headers):
            if name == 'timestamp':
                continue
            values = cols[i]
            stats[name] = {
                'min': min(values),
                'max': max(values),
                'avg': sum(values) / len(values)
            }

        # Строим график (обороты + температура) в памяти и кодируем в base64
        plot_img_base64 = Reporter._make_plot(data, headers)

        date_str = time.strftime(
            '%Y-%m-%d %H:%M:%S', time.localtime(session.start_time))

        # HTML-шаблон
        html = f"""<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <title>Отчёт об испытании</title>
    <style>
        body {{ font-family: Arial, sans-serif; margin: 40px; }}
        h1, h2 {{ color: #2c3e50; }}
        table {{ border-collapse: collapse; width: 100%; margin-bottom: 20px; }}
        th, td {{ border: 1px solid #bdc3c7; padding: 8px 12px; text-align: center; }}
        th {{ background-color: #ecf0f1; }}
        .success {{ color: green; font-weight: bold; }}
        .fail {{ color: red; font-weight: bold; }}
        .log {{ font-family: monospace; font-size: 0.9em; }}
        img {{ max-width: 100%; height: auto; margin: 20px 0; }}
    </style>
</head>
<body>
    <h1>Отчёт об испытании дизельного двигателя</h1>
    <h2>1. Общая информация</h2>
    <table>
        <tr><th>Параметр</th><th>Значение</th></tr>
        <tr><td>Дата начала</td><td>{date_str}</td></tr>
        <tr><td>Оператор</td><td>{session.operator}</td></tr>
        <tr><td>Режим обкатки</td><td>{session.mode.display_name}</td></tr>
        <tr><td>Заданная длительность основного этапа</td><td>{session.duration} с</td></tr>
        <tr><td>Длительность прогрева</td><td>{session.warmup_duration} с</td></tr>
        <tr><td>Целевое значение</td><td>{session.target}</td></tr>
    </table>

    <h2>2. Критические пределы</h2>
    <table>
        <tr><th>Параметр</th><th>Предел</th></tr>
        <tr><td>Макс. температура ДВС</td><td>{session.limits.max_engine_temp} °C</td></tr>
        <tr><td>Мин. давление масла</td><td>{session.limits.min_oil_pressure} бар</td></tr>
        <tr><td>Макс. давление масла</td><td>{session.limits.max_oil_pressure} бар</td></tr>
        <tr><td>Мин. давление топлива</td><td>{session.limits.min_fuel_pressure} бар</td></tr>
        <tr><td>Макс. давление топлива</td><td>{session.limits.max_fuel_pressure} бар</td></tr>
        <tr><td>Макс. давление наддува</td><td>{session.limits.max_boost_pressure} бар</td></tr>
        <tr><td>Макс. обороты</td><td>{session.limits.max_engine_rpm} об/мин</td></tr>
        <tr><td>Макс. температура ЭД</td><td>{session.limits.max_dyno_motor_temp} °C</td></tr>
        <tr><td>Макс. температура резистора</td><td>{session.limits.max_resistor_temp} °C</td></tr>
    </table>

    <h2>3. Фактические параметры</h2>
    <table>
        <tr><th>Параметр</th><th>Минимум</th><th>Максимум</th><th>Среднее</th></tr>
"""
        for name, s in stats.items():
            html += f"""        <tr>
            <td>{name}</td>
            <td>{s['min']:.2f}</td>
            <td>{s['max']:.2f}</td>
            <td>{s['avg']:.2f}</td>
        </tr>
"""
        html += """    </table>

    <h2>4. График изменения параметров</h2>
"""
        if plot_img_base64:
            html += f'    <img src="data:image/png;base64,{plot_img_base64}" alt="График">\n'
        else:
            html += '    <p>Не удалось построить график.</p>\n'

        html += """    <h2>5. Журнал событий</h2>
"""
        if event_log and len(event_log) > 0:
            html += '    <table class="log"><tr><th>Время</th><th>Тип</th><th>Сообщение</th></tr>\n'
            for tm, typ, msg in event_log:
                html += f'    <tr><td>{tm}</td><td>{typ}</td><td>{msg}</td></tr>\n'
            html += '    </table>\n'
        else:
            html += '    <p>Событий не зафиксировано.</p>\n'

        html += """    <h2>6. Итог испытания</h2>
"""
        if session.final_state == BreakInState.STOPPED:
            html += '    <p class="success">Испытание успешно завершено в штатном режиме.</p>\n'
        elif session.final_state == BreakInState.EMERGENCY:
            html += '    <p class="fail">Испытание аварийно остановлено из-за нарушения критических пределов!</p>\n'
        else:
            html += f'    <p>Завершено с состоянием: {session.final_state.name}</p>\n'

        html += """</body>
</html>"""

        report_path = csv_path.replace('.csv', '_report.html')
        with open(report_path, 'w', encoding='utf-8') as f:
            f.write(html)

        return report_path

    # ------------------------------------------------------------------
    # Вспомогательный метод построения графика
    # ------------------------------------------------------------------
    @staticmethod
    def _make_plot(data: list, headers: list) -> str:
        """
        Строит комбинированный график: обороты (RPM) и температура ДВС.
        Возвращает строку base64 для встраивания в HTML.
        """
        try:
            # Преобразуем данные в словарь столбцов
            cols = {name: [row[i] for row in data]
                    for i, name in enumerate(headers)}

            # Относительное время (сдвиг на первую метку)
            t0 = cols['timestamp'][0]
            t = [v - t0 for v in cols['timestamp']]

            # Создаём рисунок
            fig, ax1 = plt.subplots(figsize=(10, 4))

            color1 = 'tab:blue'
            ax1.set_xlabel('Время (с)')
            ax1.set_ylabel('Обороты (об/мин)', color=color1)
            ax1.plot(t, cols['engine_rpm'], color=color1, label='Обороты')
            ax1.tick_params(axis='y', labelcolor=color1)

            ax2 = ax1.twinx()
            color2 = 'tab:red'
            ax2.set_ylabel('Температура ДВС (°C)', color=color2)
            ax2.plot(t, cols['engine_temp'], color=color2, label='Темп. ДВС')
            ax2.tick_params(axis='y', labelcolor=color2)

            fig.tight_layout()
            lines1, labels1 = ax1.get_legend_handles_labels()
            lines2, labels2 = ax2.get_legend_handles_labels()
            ax1.legend(lines1 + lines2, labels1 + labels2, loc='upper left')

            # Сохраняем в буфер
            buf = BytesIO()
            plt.savefig(buf, format='png', dpi=150)
            plt.close(fig)
            buf.seek(0)
            img_base64 = base64.b64encode(buf.read()).decode('utf-8')
            buf.close()
            return img_base64
        except Exception as e:
            print(f"Ошибка построения графика: {e}")
            return ""
