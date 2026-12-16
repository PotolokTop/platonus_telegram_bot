"""Academic periods configured for the student served by this bot."""

from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
import json
from pathlib import Path


class Mode(StrEnum):
    STUDY = "учёба"
    EXAMS = "сессия"
    BREAK = "каникулы"
    PREPARATION = "подготовка к семестру"
    PRACTICE = "практика"
    ATTESTATION = "итоговая аттестация"
    UNKNOWN = "календарь не задан на эту дату"


def day_notice(mode: Mode | None) -> str | None:
    return {
        Mode.BREAK: "Каникулы. Пар нет.",
        Mode.PREPARATION: "Каникулы. Бот проверяет расписание на следующий семестр.",
        Mode.PRACTICE: "По академическому календарю идёт практика.",
        Mode.UNKNOWN: "Для этой даты нет данных в академическом календаре.",
    }.get(mode)


def week_activity(target, mode_on):
    monday = target - timedelta(days=target.weekday())
    lessons, exams = [], []
    for weekday in range(1, 8):
        day = monday + timedelta(days=weekday - 1)
        mode = mode_on(day)
        if mode in (None, Mode.STUDY):
            lessons.append(weekday)
        elif mode in (Mode.EXAMS, Mode.ATTESTATION):
            exams.append(day)
    return monday, lessons, exams


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    mode: Mode


@dataclass(frozen=True)
class AcademicCalendar:
    periods: tuple[Period, ...]

    @classmethod
    def load(cls, path: str):
        rows = json.loads(Path(path).read_text(encoding="utf-8"))
        periods = tuple(
            Period(date.fromisoformat(row["start"]), date.fromisoformat(row["end"]), Mode(row["mode"]))
            for row in rows
        )
        if not periods or any(period.start >= period.end for period in periods):
            raise ValueError("Некорректные границы академического календаря")
        if any(previous.end != current.start for previous, current in zip(periods, periods[1:])):
            raise ValueError("Периоды академического календаря должны идти подряд")
        return cls(periods)

    def mode_on(self, today: date) -> Mode:
        for index, period in enumerate(self.periods):
            if period.start <= today < period.end:
                next_period = self.periods[index + 1] if index + 1 < len(self.periods) else None
                if (
                    period.mode == Mode.BREAK and next_period and next_period.mode == Mode.STUDY
                    and today >= next_period.start - timedelta(days=7)
                ):
                    return Mode.PREPARATION
                return period.mode
        return Mode.UNKNOWN

    def next_study_start(self, today: date) -> date | None:
        return next((p.start for p in self.periods if p.start > today and p.mode == Mode.STUDY), None)


class AcademicCalendarMixin:
    def academic_mode(self, day: date | None = None) -> Mode | None:
        if self.academic_calendar is None:
            return None
        return self.academic_calendar.mode_on(day or self._now().date())

    def pending_semester_start(self, day: date, mode: Mode | None) -> date | None:
        if mode == Mode.PREPARATION:
            return self.academic_calendar.next_study_start(day)
        if mode == Mode.STUDY:
            for period in self.academic_calendar.periods:
                if period.start <= day < period.end:
                    prefix = f"semester_announcement:{period.start.isoformat()}"
                    if self.storage.get_setting(f"{prefix}:start") and not self.storage.get_setting(f"{prefix}:ready"):
                        return period.start
                    break
        return None

    async def announce_semester(self, context, start: date, *, schedule_ready: bool = False):
        from .formatters import format_date

        owner = self.owner_chat_id()
        if owner is None:
            return
        event = "ready" if schedule_ready else "start"
        key = f"semester_announcement:{start.isoformat()}:{event}"
        if self.storage.get_setting(key):
            return
        if schedule_ready:
            text = "Расписание на новый семестр загружено. /week"
        else:
            text = f"Новый семестр начинается {format_date(start, with_weekday=False)}."
        await self._send(context.bot, owner, text)
        self.storage.set_setting(key, "1")
