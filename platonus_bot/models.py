from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True, slots=True)
class Lesson:
    number: int
    sub_number: int
    start: str
    finish: str
    subject: str
    lesson_type: str = ""
    tutor: str = ""
    building: str = ""
    auditory: str = ""
    online: bool = False
    webinar_link: str = ""


@dataclass(frozen=True, slots=True)
class DaySchedule:
    day: date
    week_number: int
    lessons: tuple[Lesson, ...] = field(default_factory=tuple)
    backup_at: str | None = None


@dataclass(frozen=True, slots=True)
class WeekSchedule:
    monday: date
    week_number: int
    days: dict[int, tuple[Lesson, ...]]
    backup_at: str | None = None


@dataclass(frozen=True, slots=True)
class Exam:
    subject: str
    date: str
    time: str
    auditory: str
    exam_type: str = "Экзамен"
    exam_id: str = ""


@dataclass(frozen=True, slots=True)
class GradeEntry:
    key: str
    subject: str
    label: str
    value: str
    record_date: str = ""
    rating_number: int | None = None
    lesson_group: str = ""
    tutors: str = ""


@dataclass(frozen=True, slots=True)
class GradeChange:
    entry: GradeEntry
    old_value: str | None
    removed: bool = False
