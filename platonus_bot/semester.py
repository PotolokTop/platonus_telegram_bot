from collections import Counter
from dataclasses import asdict
from datetime import datetime, time, timedelta
import hashlib
import logging
import re

from .academic_calendar import Mode
from .formatters import format_exams, h
from .models import DaySchedule, Exam, Lesson, WeekSchedule
from .platonus import PlatonusError, _parse_date

LOGGER = logging.getLogger(__name__)


def _recent_exam_copy(rows, stored_period, known_period, checked_at, last_error, now):
    if rows is None or last_error or not checked_at:
        return None
    if stored_period and known_period and stored_period != ":".join(known_period):
        return None
    try:
        checked = datetime.fromisoformat(checked_at)
        if checked.tzinfo is None:
            return None
        if checked.astimezone(now.tzinfo).date() == now.date() and timedelta() <= now - checked < timedelta(seconds=45):
            return [Exam(**row) for row in rows]
    except (TypeError, ValueError):
        pass
    return None


def _exam_start(exam, zone):
    day = _parse_date(exam.date)
    start = re.match(r"^\s*(\d{1,2}):(\d{2})(?=$|[:\s–—-])", exam.time)
    if day is not None and start is not None:
        try:
            return datetime.combine(day, time(*map(int, start.groups())), zone)
        except ValueError:
            pass
    return None


def _exam_changes(previous, current, now):
    def subject_key(exam):
        return exam.subject.casefold().strip(), exam.exam_type.casefold().strip()

    old_counts = Counter(map(subject_key, previous))
    new_counts = Counter(map(subject_key, current))
    by_id = {exam.exam_id: exam for exam in current if exam.exam_id}
    by_subject = {subject_key(exam): exam for exam in current}
    messages = []
    for old in previous:
        key = subject_key(old)
        new = by_id.get(old.exam_id)
        if new is None and old_counts[key] == new_counts[key] == 1:
            new = by_subject[key]
        old_start = _exam_start(old, now.tzinfo)
        new_start = _exam_start(new, now.tzinfo) if new else None
        if not any(start and start > now for start in (old_start, new_start)):
            continue
        if new is None:
            # Without an event ID, ambiguous subject matches cannot prove removal.
            if not new_counts[key] or old.exam_id:
                messages.append(f"❌ <b>Экзамен снят с расписания</b>\n\n{format_exams([old])}")
            continue
        before = (old.date, old.time, old.auditory)
        after = (new.date, new.time, new.auditory)
        if before == after:
            continue

        def description(exam):
            return h(" · ".join(part for part in (exam.date, exam.time, exam.auditory) if part))

        messages.append(
            f"🔄 <b>Изменилось расписание экзамена</b>\n\n<b>{h(new.subject)}</b>"
            f"\nБыло: {description(old)}\nСтало: {description(new)}"
        )
    return messages


class SemesterMixin:
    async def refresh_semester(self, context):
        today = self._now().date()
        mode = self.academic_mode(today)
        if mode not in (None, Mode.STUDY, Mode.PREPARATION):
            return
        next_start = self.pending_semester_start(today, mode)
        if mode == Mode.PREPARATION and next_start is not None:
            await self.announce_semester(context, next_start)
        try:
            initial = await self.platonus.schedule_initial()
            start = _parse_date(initial.get("startSemesterPeriod"))
            finish = _parse_date(initial.get("finishSemesterPeriod"))
            if not start or not finish or not 0 <= (finish - start).days <= 200:
                raise PlatonusError("Некорректные границы семестра")
            if next_start is not None and start != next_start:
                return
            monday = start - timedelta(days=start.weekday())
            weeks = {}
            while monday <= finish:
                week_number = 1 + (monday - start + timedelta(days=start.weekday())).days // 7
                checked_at = self._now().isoformat()
                week = await self.platonus.get_week_schedule(
                    monday, today=today, initial=initial, week_number=week_number
                )
                weeks[monday.isoformat()] = {
                    "number": week.week_number, "days": asdict(week)["days"], "at": checked_at,
                }
                monday += timedelta(days=7)
            if next_start is not None and not any(
                any(week["days"].values()) for week in weeks.values()
            ):
                return
            self.storage.json_set("semester_schedule", {
                "start": start.isoformat(), "finish": finish.isoformat(),
                "updated": self._now().isoformat(), "weeks": weeks,
            })
            self.storage.delete_setting("semester_backup_error")
            LOGGER.info("Резервная копия расписания обновлена (%s недель)", len(weeks))
            if next_start is not None:
                await self.announce_semester(context, next_start, schedule_ready=True)
        except PlatonusError as exc:
            self.storage.set_setting("semester_backup_error", str(exc))
            LOGGER.warning("Копия расписания сохранена без обновления: %s", exc)

    def _saved_week(self, target):
        snapshot = self.storage.json_get("semester_schedule") or {}
        monday = target - timedelta(days=target.weekday())
        saved = snapshot.get("weeks", {}).get(monday.isoformat())
        if saved:
            return WeekSchedule(monday, saved["number"], {
                int(day): tuple(Lesson(**item) for item in lessons)
                for day, lessons in saved["days"].items()
            }, backup_at=saved.get("at") or snapshot.get("updated") or "")
        return None

    def _schedule_status(self, source, error=None):
        self.storage.set_setting("schedule_source", source)
        if error is not None:
            self.storage.set_setting("last_schedule_error", str(error))
        else:
            self.storage.set_setting("last_schedule_check", self._now().isoformat())
            self.storage.delete_setting("last_schedule_error")

    async def _week_with_backup(self, target, *, today=None):
        try:
            week = await self.platonus.get_week_schedule(target, today=today)
        except PlatonusError as exc:
            self._schedule_status("backup", exc)
            saved = self._saved_week(target)
            if saved is None:
                raise
            days = {}
            timestamps = []
            for weekday in range(1, 8):
                day = saved.monday + timedelta(days=weekday - 1)
                cached = self._saved_day(day, saved)
                days[weekday] = cached.lessons
                timestamps.append(cached.backup_at or "")
            return WeekSchedule(saved.monday, saved.week_number, days, backup_at=min(timestamps))
        self._schedule_status("live")
        for weekday, lessons in week.days.items():
            day = week.monday + timedelta(days=weekday - 1)
            self._save_live_day(DaySchedule(day, week.week_number, lessons))
        return week

    def _save_live_day(self, schedule):
        self.storage.json_set(f"schedule_day_live:{schedule.day}", {
            "at": self._now().isoformat(), "number": schedule.week_number,
            "lessons": [asdict(lesson) for lesson in schedule.lessons],
        })

    def _saved_day(self, target, week):
        latest = self.storage.json_get(f"schedule_day_live:{target}")
        week_at = (week.backup_at or "") if week else ""
        if latest and latest["at"] >= week_at:
            return DaySchedule(
                target, latest["number"], tuple(Lesson(**item) for item in latest["lessons"]),
                backup_at=latest["at"],
            )
        if week:
            return DaySchedule(
                target, week.week_number, week.days.get(target.isoweekday(), ()),
                backup_at=week_at,
            )
        return None

    async def _day_with_backup(self, target, *, today=None):
        try:
            day = await self.platonus.get_day_schedule(target, today=today)
        except PlatonusError as exc:
            self._schedule_status("backup", exc)
            cached = self._saved_day(target, self._saved_week(target))
            if cached is None:
                raise
            return cached
        self._schedule_status("live")
        self._save_live_day(day)
        return day

    async def _exams_with_backup(self, *, with_source=False, reuse_recent=False):
        async with self._exam_lock:
            previous = self.storage.json_get("exam_schedule")
            now = self._now()
            midnight = now.date()
            if reuse_recent:
                known_period = self.platonus.last_exam_period or self.platonus.last_academic_period
                recent = _recent_exam_copy(
                    previous, self.storage.get_setting("exam_schedule_period"), known_period,
                    self.storage.get_setting("last_exam_check"), self.storage.get_setting("last_exam_error"), now,
                )
                if recent is not None:
                    return (recent, None) if with_source else recent
            try:
                exams = await self.platonus.get_exams()
            except PlatonusError as exc:
                self.storage.set_setting("last_exam_error", str(exc))
                if previous is None:
                    raise
                known_period = self.platonus.last_exam_period or self.platonus.last_academic_period
                stored_period = self.storage.get_setting("exam_schedule_period")
                if stored_period and known_period and stored_period != ":".join(known_period):
                    raise
                saved = [Exam(**row) for row in previous]
                upcoming = [exam for exam in saved if (_parse_date(exam.date) or midnight) >= midnight]
                return (upcoming, self.storage.get_setting("last_exam_check", "")) if with_source else upcoming
            now = self._now()
            period = self.platonus.last_exam_period
            period_text = ":".join(period) if period else None
            saved_period = self.storage.get_setting("exam_schedule_period")
            comparable = previous is not None and period_text is not None and saved_period == period_text
            changes = _exam_changes([Exam(**row) for row in previous], exams, now) if comparable else []
            self.storage.store_exam_schedule(
                [asdict(exam) for exam in exams], period_text, now.isoformat(),
                self.owner_chat_id(), changes,
            )
            return (exams, None) if with_source else exams

    async def scheduled_exams(self, context):
        if self.academic_mode() not in (None, Mode.STUDY, Mode.EXAMS, Mode.ATTESTATION):
            return
        owner = self.owner_chat_id()
        if owner is None:
            return
        issues = []
        try:
            exams = await self._exams_with_backup()
        except PlatonusError as exc:
            LOGGER.warning("Расписание экзаменов недоступно: %s", exc)
            exams = []
        for notification_id, text in self.storage.pending_exam_notifications(owner):
            try:
                await self._send(context.bot, owner, text)
            except Exception:
                issues.append("Не доставлено изменение расписания")
                LOGGER.exception("Уведомление об изменении экзамена будет повторено")
                break
            self.storage.mark_exam_notification_sent(notification_id)
        now = self._now()
        for exam in exams:
            starts = _exam_start(exam, now.tzinfo)
            if starts is None:
                issues.append(f"Некорректные дата или время начала: {exam.subject}")
                continue
            if not now < starts <= now + timedelta(hours=24):
                continue
            key = "|".join((exam.subject, starts.isoformat(), exam.exam_type))
            receipt = "exam:" + hashlib.sha256(key.encode()).hexdigest()
            if self.storage.reminder_sent(owner, receipt):
                continue
            try:
                await self._send(context.bot, owner, "⏰ <b>Экзамен в ближайшие 24 часа</b>\n\n" + format_exams([exam]))
            except Exception:
                issues.append(f"Ошибка доставки: {exam.subject}")
                LOGGER.exception("Экзаменационное напоминание будет повторено")
                continue
            self.storage.mark_reminder_sent(owner, receipt, starts.date())

        if issues:
            self.storage.set_setting("exam_reminder_error", "; ".join(issues))
        else:
            self.storage.delete_setting("exam_reminder_error")

        if issues:
            self.storage.set_setting("exam_reminder_error", "; ".join(issues))
        else:
            self.storage.delete_setting("exam_reminder_error")
