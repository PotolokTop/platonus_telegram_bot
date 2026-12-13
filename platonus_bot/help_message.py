"""Command guide shared by Rich Messages and the text fallback."""

from .formatters import h
from .ui import button, keyboard


def help_keyboard():
    return keyboard([
        [button("Меню", "nav:menu"), button("Экзамены", "nav:exams")],
        [button("Оценки", "nav:grades"), button("Материалы", "u:home:0")],
    ])


def help_content(*, mini_app, extra_materials, exam_changes, calendar=False, shared_accounts=False):
    grades = [
        "/grades открывает РК1, РК2, экзамен и итог. Выбери предмет для истории по датам.",
        "/check проверяет изменения оценок сейчас.",
    ]
    if mini_app:
        grades.insert(0, "Кнопка «Журнал» рядом с полем ввода открывает оценки в Mini App.")
    if shared_accounts:
        grades.append("В журнале можно управлять приглашениями и разрешениями на просмотр.")

    exams = ["/exams показывает ближайший экзамен и остальное расписание. Напомню за сутки."]
    if exam_changes:
        exams.append("О переносе, смене аудитории и отмене сообщу отдельно.")

    schedule = ["В /menu есть кнопки «Сегодня», «Завтра», «Следующая пара» и «Неделя»."]
    if calendar:
        schedule.append("В сессию дневные кнопки показывают экзамены. В каникулы напоминания о парах выключены.")
    schedule.append("/export скачивает календарь недели, /export next даёт следующую неделю.")

    material_kind = "УМКД и файлы по предмету" if extra_materials else "УМКД по предмету"
    sections = [
        ("Оценки", grades),
        ("Экзамены", exams),
        ("Расписание", schedule),
        ("Материалы", [f"/umkd открывает {material_kind}. /umkdall скачивает архив."]),
        ("Настройки", ["/settings управляет напоминаниями. /status показывает состояние проверок."]),
    ]
    rich = ["<h2>Справка</h2>"]
    plain = ["<b>Справка</b>"]
    for title, lines in sections:
        paragraphs = "".join(f"<p>{h(line)}</p>" for line in lines)
        rich.append(f"<details><summary>{h(title)}</summary>{paragraphs}</details>")
        plain.append(f"<b>{h(title)}</b>\n" + "\n".join(h(line) for line in lines))
    return "".join(rich), "\n\n".join(plain)
