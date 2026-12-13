from datetime import datetime

from .formatters import format_date, h
from .platonus import _parse_date
from .semester import _exam_start


def exam_content(exams, now, backup_at=None, *, target=None, exam_days=(), nearest=False):
    title = "Экзамены"
    if target is not None:
        title += f" · {format_date(target, with_weekday=False)}"
    elif exam_days:
        title = "Экзамены на неделе"
    rich = [f"<h2>{h(title)}</h2>"]
    plain = [f"<b>{h(title)}</b>"]

    def paragraph(text):
        rich.append(f"<p>{h(text)}</p>")
        plain.append(h(text))

    def heading(text):
        rich.append(f"<h3>{h(text)}</h3>")
        plain.append(f"<b>{h(text)}</b>")

    if backup_at is not None:
        paragraph(f"Копия от {backup_at}" if backup_at else "Сохранённое расписание")

    def row(exam):
        subject = f"<b>{h(exam.subject)}</b>"
        details = [exam.time or "Время уточняется", exam.auditory]
        if exam.exam_type != "Экзамен":
            details.append(exam.exam_type)
        description = h(" · ".join(filter(None, details)))
        rich.append(f"<p>{subject}<br>{description}</p>")
        plain.append(f"{subject}\n{description}")

    if target is not None or exam_days:
        days = (target,) if target is not None else exam_days
        grouped = {day: [] for day in days}
        for exam in exams:
            day = _parse_date(exam.date)
            if day in grouped:
                grouped[day].append(exam)
        for day, scheduled in grouped.items():
            if not scheduled:
                continue
            scheduled.sort(key=lambda exam: _exam_start(exam, now.tzinfo) or datetime.max.replace(tzinfo=now.tzinfo))
            if exam_days:
                heading(format_date(day, with_weekday=False))
            for exam in scheduled:
                row(exam)
        if not any(grouped.values()):
            paragraph("На этот день экзаменов в расписании нет." if target is not None
                      else "На этой неделе экзаменов в расписании нет.")
        return "".join(rich), "\n\n".join(plain)

    future = []
    unconfirmed = []
    for exam in exams:
        start = _exam_start(exam, now.tzinfo)
        day = _parse_date(exam.date)
        if start is not None:
            if start > now:
                future.append((start, exam))
        elif day is None or day >= now.date():
            unconfirmed.append(exam)
    future.sort(key=lambda item: item[0])
    if nearest and future:
        future = future[:1]
        unconfirmed = []

    if future:
        start, exam = future[0]
        day = start.date()
        heading(f"Ближайший · {format_date(day, with_weekday=False)}")
        row(exam)
        group_date = None
        for start, exam in future[1:]:
            if start.date() != group_date:
                group_date = start.date()
                heading(format_date(group_date, with_weekday=False))
            row(exam)

    if unconfirmed:
        heading("Время уточняется")
        for exam in unconfirmed:
            if exam.date:
                paragraph(exam.date)
            row(exam)
    elif not future:
        paragraph("Ближайших экзаменов нет." if exams else "Расписание пока пустое.")

    return "".join(rich), "\n\n".join(plain)
