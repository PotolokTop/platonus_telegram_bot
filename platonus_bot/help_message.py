"""User-facing command guide shared by Rich Messages and the text fallback."""

from .formatters import h
from .ui import button, keyboard


def help_keyboard():
    return keyboard([
        [button("Оценки", "nav:grades"), button("Сегодня", "nav:today")],
        [button("Материалы", "u:home:0"), button("Настройки", "nav:settings")],
    ])


def help_content(*, mini_app, extra_materials, exam_changes):
    intro = "Начни с /menu или выбери нужный раздел ниже."
    grades = [
        "/grades — выбери студента и предмет. В сводке видны РК1, РК2, экзамен и итог. "
        "В карточке предмета — диаграммы и история оценок по датам.",
        "/check — проверить изменения оценок основного аккаунта сейчас.",
    ]
    if mini_app:
        grades.insert(1,
            "Кнопка «Открыть оценки» открывает Mini App внутри Telegram. В ней кольца заполняются "
            "один раз при открытии предмета. Если ссылка устарела, открой /grades заново.")
    exams = [
        "/exams — даты, время и аудитории. Бот напомнит за 24 часа по часовому поясу из /status.",
    ]
    if exam_changes:
        exams.append("Бот также сообщает о переносе, смене аудитории и отмене будущего экзамена.")

    material_kind = "полный УМКД и отдельные разделы" if extra_materials else "полный PDF УМКД"
    sections = [
        ("Оценки", grades),
        ("Сессия", exams),
        ("Занятия", [
            "/today, /tomorrow, /week — расписание. /next — ближайшая пара.",
            "Напоминания о парах приходят за 15, 10 и 5 минут. При сбое Platonus бот может показать сохранённое расписание.",
            "/export — календарь текущей недели. /export next — календарь следующей недели.",
        ]),
        ("Учебные материалы", [
            f"/umkd — выбери предмет, чтобы скачать {material_kind}.",
            f"/umkdall — {material_kind} по всем предметам в ZIP.",
        ]),
        ("Настройки и состояние", [
            "/settings — переключатели напоминаний о парах и уведомлений об изменениях расписания.",
            "/status — часовой пояс, время проверок и ошибки обмена с Platonus.",
        ]),
    ]
    rich = ["<h2>Как пользоваться ботом</h2>", f"<p>{h(intro)}</p>"]
    plain = ["<b>Как пользоваться ботом</b>", h(intro)]
    for title, lines in sections:
        paragraphs = "".join(f"<p>{h(line)}</p>" for line in lines)
        rich.append(f"<details><summary>{h(title)}</summary>{paragraphs}</details>")
        plain.append(f"<b>{h(title)}</b>\n" + "\n".join(h(line) for line in lines))
    return "".join(rich), "\n\n".join(plain)
