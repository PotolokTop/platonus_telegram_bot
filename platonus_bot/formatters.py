from __future__ import annotations

import html
import re
from collections import defaultdict
from datetime import date, timedelta
from urllib.parse import urlparse

from .journal_columns import dated_grade_caption, label_with_rating
from .models import DaySchedule, Exam, GradeChange, GradeEntry, Lesson, WeekSchedule


WEEKDAYS = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)

MONTHS = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)


def h(value: object) -> str:
    return html.escape(str(value), quote=True)


def format_date(value: date, *, with_weekday: bool = True) -> str:
    core = f"{value.day} {MONTHS[value.month - 1]}"
    if with_weekday:
        return f"{WEEKDAYS[value.weekday()]}, {core}"
    return core


def _valid_link(value: str) -> bool:
    try:
        parsed = urlparse(value)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def format_lesson(lesson: Lesson) -> str:
    if lesson.start and lesson.finish:
        time_text = f"{h(lesson.start)}–{h(lesson.finish)}"
    elif lesson.start:
        time_text = h(lesson.start)
    else:
        time_text = f"пара №{lesson.number}"

    lines = [f"⏰ <b>{time_text}</b>  <b>{h(lesson.subject)}</b>"]
    details = [part for part in (lesson.lesson_type, lesson.tutor) if part]
    if details:
        lines.append(h(" · ".join(details)))

    locations: list[str] = []
    if lesson.building:
        locations.append(lesson.building)
    if lesson.auditory and lesson.auditory not in lesson.building:
        locations.append(lesson.auditory)
    if locations:
        lines.append(f"🏫 {h(', '.join(locations))}")
    if lesson.online:
        if lesson.webinar_link and _valid_link(lesson.webinar_link):
            lines.append(f'🌐 <a href="{h(lesson.webinar_link)}">Онлайн-занятие</a>')
        else:
            lines.append("🌐 Онлайн-занятие")
    return "\n".join(lines)


def format_day_schedule(schedule: DaySchedule, *, title: str | None = None) -> str:
    heading = title or format_date(schedule.day).capitalize()
    lines = [
        f"📅 <b>{h(heading)}</b>",
        f"Учебная неделя: <b>{schedule.week_number}</b>",
    ]
    if not schedule.lessons:
        lines.append("\nЗанятий в расписании нет.")
    else:
        lines.append("")
        lines.append("\n\n".join(format_lesson(lesson) for lesson in schedule.lessons))
    return "\n".join(lines)


def format_week_schedule(schedule: WeekSchedule, *, weekdays=range(1, 8)) -> str:
    sunday = schedule.monday + timedelta(days=6)
    sections = [
        (
            f"🗓 <b>Учебная неделя {schedule.week_number}</b>\n"
            f"{h(format_date(schedule.monday, with_weekday=False))} — "
            f"{h(format_date(sunday, with_weekday=False))}"
        )
    ]
    for weekday in weekdays:
        day = schedule.monday + timedelta(days=weekday - 1)
        lessons = schedule.days.get(weekday, ())
        day_heading = f"<b>{h(format_date(day).capitalize())}</b>"
        if lessons:
            content = "\n\n".join(format_lesson(lesson) for lesson in lessons)
            sections.append(f"{day_heading}\n{content}")
        elif weekday <= 6:
            sections.append(f"{day_heading}\nЗанятий нет")
    return "\n\n".join(sections)


def format_exams(exams: list[Exam]) -> str:
    if not exams:
        return "🎓 <b>Расписание экзаменов</b>\n\nЭкзамены пока не опубликованы."
    blocks = ["🎓 <b>Расписание экзаменов</b>"]
    for exam in exams:
        when = " ".join(part for part in (exam.date, exam.time) if part) or "Дата не указана"
        lines = [f"<b>{h(exam.subject)}</b>", f"🕒 {h(when)}"]
        if exam.auditory:
            lines.append(f"🏫 {h(exam.auditory)}")
        if exam.exam_type != "Экзамен":
            lines.append(h(exam.exam_type))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def format_grades(entries: list[GradeEntry]) -> str:
    if not entries:
        return (
            "📊 <b>Оценки</b>\n\n"
            "В текущем журнале оценки не найдены или журнал еще пуст."
        )
    grouped: dict[str, list[GradeEntry]] = defaultdict(list)
    for entry in entries:
        grouped[entry.subject].append(entry)

    blocks = ["📊 <b>Оценки за текущий семестр</b>"]
    for subject in sorted(grouped, key=str.casefold):
        lines = [f"<b>{h(subject)}</b>"]
        seen: set[tuple[str, str]] = set()
        for entry in grouped[subject]:
            item = (entry.label, entry.value)
            if item in seen:
                continue
            seen.add(item)
            lines.append(f"• {h(entry.label)}: <b>{h(entry.value)}</b>")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def format_grade_changes(changes: list[GradeChange]) -> str:
    blocks = ["<b>Изменения в журнале</b>"]
    for change in changes:
        entry = change.entry
        if change.removed:
            value = f"Удалена оценка <b>{h(change.old_value)}</b>"
        elif change.old_value is None:
            value = f"Новая оценка <b>{h(entry.value)}</b>"
        else:
            value = f"{h(change.old_value)} → <b>{h(entry.value)}</b>"
        label = dated_grade_caption(label_with_rating(entry.label, entry.rating_number))
        if label in ("Итого", "Итоговая"):
            label = "Итоговая оценка"
        blocks.append(f"<b>{h(entry.subject)}</b>\n{h(label)}\n{value}")
    return "\n\n".join(blocks)


def split_html(text: str, limit: int = 3900) -> list[str]:
    if len(text) <= limit:
        return [text]
    paragraphs = text.split("\n\n")
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        candidate = paragraph if not current else f"{current}\n\n{paragraph}"
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
            current = ""
        if len(paragraph) <= limit:
            current = paragraph
            continue
        lines = paragraph.splitlines()
        for line in lines:
            candidate = line if not current else f"{current}\n{line}"
            if len(candidate) <= limit:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                if len(line) <= limit:
                    current = line
                    continue
                # Inline Telegram markup and entities must each stay intact.
                current = ""
                plain = html.unescape(re.sub(r"<[^>]+>", "", line))
                for char in plain:
                    escaped = h(char)
                    if len(current) + len(escaped) > limit:
                        chunks.append(current)
                        current = ""
                    current += escaped
    if current:
        chunks.append(current)
    return chunks
