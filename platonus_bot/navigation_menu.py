"""Navigation shared by the /menu command and its schedule submenu."""

from telegram import InlineKeyboardButton, WebAppInfo

from .academic_calendar import Mode
from .ui import button, keyboard


def _schedule_rows():
    return [
        [button("Сегодня", "nav:today"), button("Завтра", "nav:tomorrow")],
        [button("Следующая пара", "nav:next"), button("Неделя", "nav:week")],
    ]


def main_menu(mode, journal_url=""):
    journal = (
        InlineKeyboardButton("Журнал", web_app=WebAppInfo(journal_url))
        if journal_url else button("Журнал", "nav:grades")
    )
    exams = button("Экзамены", "nav:exams")
    schedule = button("Расписание", "nav:schedule")
    settings = button("Настройки", "nav:settings")
    materials = [button("Материалы", "u:home:0"), button("Все PDF в ZIP", "nav:umkdall")]

    if mode in (None, Mode.STUDY):
        rows = _schedule_rows() + [[exams, journal], materials, [button("В календарь", "nav:export"), settings]]
    elif mode in (Mode.EXAMS, Mode.ATTESTATION):
        rows = [[exams, journal], [schedule, settings], materials]
    else:
        rows = [[journal, schedule], [exams, settings], materials]

    title = f"Меню · {mode.value}" if mode not in (None, Mode.UNKNOWN) else "Меню"
    return f"<b>{title}</b>", keyboard(rows)


def schedule_menu():
    return "<b>Расписание</b>", keyboard(_schedule_rows() + [
        [button("В календарь", "nav:export"), button("В меню", "nav:menu")],
    ])
