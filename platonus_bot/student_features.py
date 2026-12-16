from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import math
import re
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone

from .navigation_menu import main_menu, schedule_menu
from .academic_calendar import Mode, day_notice, week_activity
from .formatters import format_date, format_day_schedule, h
from .materials import MaterialsMixin
from .models import DaySchedule, Lesson, WeekSchedule
from .platonus import PlatonusError, _parse_date
from .semester import _exam_start
from .ui import button, keyboard

LOGGER = logging.getLogger(__name__)
LEADS = (15, 10, 5)


def lesson_start(day, lesson, zone):
    try:
        parsed = datetime.strptime(lesson.start[:5], '%H:%M').time()
        return datetime.combine(day, parsed, tzinfo=zone)
    except (ValueError, TypeError):
        return None


def lesson_identity(day, lesson):
    return hashlib.sha256(json.dumps(
        [day.isoformat(), lesson.number, lesson.sub_number,
         lesson.start, lesson.subject, lesson.lesson_type], ensure_ascii=False
    ).encode()).hexdigest()[:24]


def reminder_candidates(schedule, now):
    if schedule.day.weekday() == 6:
        return []
    result = []
    for lesson in schedule.lessons:
        start = lesson_start(schedule.day, lesson, now.tzinfo)
        if start is None or start <= now:
            continue
        identity = lesson_identity(schedule.day, lesson)
        for lead in LEADS:
            elapsed = (now - (start - timedelta(minutes=lead))).total_seconds()
            # A small delivery window tolerates polling drift. Missed reminders
            # after long downtime are not replayed in a burst.
            if 0 <= elapsed < 60:
                result.append((identity + ':' + str(lead), lead, lesson, start))
    return result


def schedule_fingerprint(schedule):
    return json.dumps(sorted((asdict(x) for x in schedule.lessons),
                             key=lambda x: json.dumps(x, sort_keys=True)),
                      ensure_ascii=False, sort_keys=True)


def calendar_bytes(schedule, zone, exams=()):
    def escape(text):
        return str(text).replace('\\', '\\\\').replace('\r\n', '\n').replace('\r', '\n').replace('\n', '\\n').replace(';', '\\;').replace(',', '\\,')

    lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Platonus Bot//Schedule//RU',
             'CALSCALE:GREGORIAN', 'METHOD:PUBLISH']
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    for weekday, lessons in sorted(schedule.days.items()):
        if not 1 <= weekday <= 6:
            continue
        day = schedule.monday + timedelta(days=weekday - 1)
        for lesson in lessons:
            start = lesson_start(day, lesson, zone)
            try:
                end = datetime.combine(day, datetime.strptime(lesson.finish[:5], '%H:%M').time(), tzinfo=zone)
            except (TypeError, ValueError):
                continue
            if start is None or end <= start:
                continue
            uid = hashlib.sha256(json.dumps([str(day),asdict(lesson)],sort_keys=True).encode()).hexdigest()[:32]
            lines += ['BEGIN:VEVENT', f'UID:{uid}@platonus-bot', f'DTSTAMP:{stamp}',
                      'DTSTART:' + start.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ'),
                      'DTEND:' + end.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ'),
                      'SUMMARY:' + escape(lesson.subject),
                      'LOCATION:' + escape(' · '.join(x for x in (lesson.building, lesson.auditory) if x)),
                      'DESCRIPTION:' + escape(' · '.join(x for x in (lesson.lesson_type,lesson.tutor) if x))]
            for minutes in LEADS:
                lines += ['BEGIN:VALARM','ACTION:DISPLAY', 'DESCRIPTION:Скоро пара',
                          f'TRIGGER:-PT{minutes}M','END:VALARM']
            lines += ['END:VEVENT']
    for exam in exams:
        start = _exam_start(exam, zone)
        if start is None:
            continue
        day = start.date()
        identity = [exam.exam_id, exam.exam_type] if exam.exam_id else [exam.subject, exam.exam_type, exam.date, exam.time]
        uid = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:32]
        lines += ['BEGIN:VEVENT', f'UID:exam-{uid}@platonus-bot', f'DTSTAMP:{stamp}',
                  'DTSTART:' + start.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')]
        finish = re.search(r'[–—-]\s*(\d{1,2}:\d{2})\s*$', exam.time)
        if finish:
            try:
                end = datetime.combine(day, datetime.strptime(finish[1], '%H:%M').time(), tzinfo=zone)
            except ValueError:
                end = None
            if end and end > start:
                lines.append('DTEND:' + end.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
        lines += ['SUMMARY:' + escape(f'{exam.exam_type} · {exam.subject}'),
                  'LOCATION:' + escape(exam.auditory),
                  'BEGIN:VALARM', 'ACTION:DISPLAY', 'DESCRIPTION:Экзамен через сутки',
                  'TRIGGER:-P1D', 'END:VALARM', 'END:VEVENT']
    lines += ['END:VCALENDAR']
    # RFC 5545 folding at <=75 bytes, preserving multibyte characters.
    folded = []
    for line in lines:
        current = ''
        for char in line:
            if len((current + char).encode('utf-8')) > 75:
                folded.append(current)
                current = ' '
            current += char
        folded.append(current)
    return ('\r\n'.join(folded) + '\r\n').encode('utf-8')


class StudentFeaturesMixin(MaterialsMixin):
    def _now(self):
        return datetime.now(self.config.timezone)

    def _remember_subjects(self, subjects):
        self.storage.json_set('known_subjects', sorted(set(subjects)))

    async def _feature_day(self, target, bot=None):
        key = 'lesson_schedule:' + target.isoformat()
        async with self._schedule_lock:
            cached = self.storage.json_get(key)
            now = self._now()
            if cached:
                try:
                    age = (now - datetime.fromisoformat(cached['at'])).total_seconds()
                    if 0 <= age < 300:
                        return DaySchedule(target, cached['week'], tuple(Lesson(**x) for x in cached['lessons']))
                except (KeyError, ValueError, TypeError):
                    cached = None
            schedule = await self._day_with_backup(target, today=now.date())
            changed = cached and schedule_fingerprint(schedule) != json.dumps(
                sorted(cached['lessons'],key=lambda x:json.dumps(x,sort_keys=True)),ensure_ascii=False,sort_keys=True)
            # Store only after a successful change notification so a failed
            # Telegram delivery is retried on the next refresh.
            if (changed and bot and target.weekday() != 6 and self.owner_chat_id()
                    and self.storage.get_setting('schedule_changes','on') == 'on'):
                await self._send(bot, self.owner_chat_id(), '🔄 <b>Расписание изменилось</b>\n\n' + format_day_schedule(schedule))
            self.storage.json_set(key, {'at':now.isoformat(),'week':schedule.week_number,
                                       'lessons':[asdict(x) for x in schedule.lessons]})
            return schedule

    async def scheduled_lessons(self, context):
        if self.academic_mode() not in (None, Mode.STUDY):
            return
        owner = self.owner_chat_id()
        if owner is None or self._now().weekday() == 6:
            return
        if not hasattr(self, '_lesson_tick_lock'):
            self._lesson_tick_lock = asyncio.Lock()
        if self._lesson_tick_lock.locked():
            return
        async with self._lesson_tick_lock:
            try:
                now = self._now()
                # Remove old receipt and schedule rows to keep storage bounded.
                self.storage.prune_reminders(now.date() - timedelta(days=14))
                self.storage.prune_day_cache(now.date() - timedelta(days=14))
                schedule = await self._feature_day(now.date(), context.bot)
                # HTTP may be slow; calculate candidates against delivery time.
                now = self._now()
                if now.weekday() == 6 or schedule.day != now.date():
                    return
                if self.storage.get_setting('lesson_reminders', 'on') == 'off':
                    return
                for identity, _, lesson, start in reminder_candidates(schedule, now):
                    if self.storage.reminder_sent(owner, identity):
                        continue
                    minutes = max(1, math.ceil((start - now).total_seconds()/60))
                    lines = [f'🔔 <b>Пара через {minutes} мин.</b>',
                             f'📘 {h(lesson.subject)}', f'🕒 {h(lesson.start)}–{h(lesson.finish)}']
                    if lesson.lesson_type:
                        lines.append(h(lesson.lesson_type))
                    if lesson.auditory or lesson.building:
                        lines.append('📍 ' + h(' · '.join(x for x in (lesson.building,lesson.auditory) if x)))
                    if lesson.tutor:
                        lines.append('👤 ' + h(lesson.tutor))
                    lines.append('УМКД по предмету: /umkd')
                    await self._send(context.bot, owner, '\n'.join(lines))
                    self.storage.mark_reminder_sent(owner,identity,now.date())
                self.storage.delete_setting('last_reminder_error')
            except PlatonusError as exc:
                self.storage.set_setting('last_reminder_error',str(exc))
                LOGGER.warning('Проверка напоминаний не выполнена: %s', exc)
            except Exception:
                self.storage.set_setting('last_reminder_error','Ошибка доставки; повтор в следующем цикле.')
                LOGGER.exception('Ошибка доставки напоминания')

    async def next_lesson(self, update, context):
        if not await self._require_owner(update):
            return
        now = self._now()
        typing = False
        try:
            for offset in range(8):
                day = now.date() + timedelta(days=offset)
                mode = self.academic_mode(day)
                if mode in (Mode.EXAMS, Mode.ATTESTATION):
                    return await self._exam_command(update, context, nearest=True)
                notice = day_notice(mode)
                if notice:
                    title = h(format_date(day, with_weekday=False))
                    return await self._reply(update, f"<b>{title}</b>\n\n{notice}")
                if day.weekday() == 6:
                    continue
                if not typing:
                    await self._typing(update, context)
                    typing = True
                schedule = await self._feature_day(day)
                upcoming = [(lesson_start(day,x,self.config.timezone),x) for x in schedule.lessons]
                upcoming = [(start,x) for start,x in upcoming if start and start > now]
                if upcoming:
                    start, lesson = min(upcoming,key=lambda x:x[0])
                    delta = max(1, math.ceil((start-now).total_seconds()/60))
                    wait = f'{delta//60} ч. {delta%60} мин.' if delta >= 60 else f'{delta} мин.'
                    text = (f'⏭ <b>Ближайшая пара</b>\n📘 {h(lesson.subject)}\n'
                            f'📆 {day:%d.%m.%Y} · {h(lesson.start)}–{h(lesson.finish)}\n'
                            f'⏳ Через {wait}\n📍 {h(lesson.building)} {h(lesson.auditory)}\n👤 {h(lesson.tutor)}')
                    return await self._reply(update,text)
            await self._reply(update,'В ближайшие 8 дней пары не найдены.')
        except PlatonusError as exc:
            await self._reply(update,'⚠️ ' + h(exc))

    async def settings(self, update, context):
        if not await self._require_owner(update):
            return
        rows = []
        options = [('lesson_reminders','Напоминания 15/10/5'),
                   ('schedule_changes','Изменения расписания')]
        for key,label in options:
            on = self.storage.get_setting(key,'on') != 'off'
            rows.append([button(('✅ ' if on else '❌ ') + label, f'cfg:{key}:{"off" if on else "on"}')])
        await self._reply(update, f'⚙️ <b>Настройки</b>\nЧасовой пояс: {h(self.config.timezone_name)}\n'
                          'Пары: напоминания за 15, 10 и 5 минут.\n'
                          'Расписание воскресенья не рассылается.\n'
                          'Изменения проверяются каждые 5 минут в дни занятий.\n'
                          'После долгого простоя пропущенные напоминания не отправляются.',keyboard(rows))

    async def export_calendar(self, update, context):
        if not await self._require_owner(update):
            return
        offset = 7 if context.args and context.args[0].lower() in {"next", "следующая"} else 0
        target = self._now().date() + timedelta(days=offset)
        monday, study_days, exam_days = week_activity(target, self.academic_mode)
        if not study_days and not exam_days:
            await self._reply(update, day_notice(self.academic_mode(target)))
            return
        try:
            schedule = WeekSchedule(monday, 0, {})
            exams = []
            if study_days:
                async with self._schedule_lock:
                    source = await self._week_with_backup(target)
                schedule = WeekSchedule(monday, source.week_number, {
                    weekday: source.days.get(weekday, ()) for weekday in study_days
                })
            if exam_days:
                rows, _ = await self._exams_with_backup(with_source=True, reuse_recent=True)
                exams = [exam for exam in rows if _parse_date(exam.date) in exam_days]
            contents = calendar_bytes(schedule, self.config.timezone, exams)
            if b"BEGIN:VEVENT" not in contents:
                await self._reply(update, "На этой неделе нет событий с указанным временем для выгрузки.")
                return
            await context.bot.send_document(
                update.effective_chat.id, document=io.BytesIO(contents),
                filename=f"schedule_{monday}.ics",
                caption="Снимок расписания недели. После изменений файл можно выгрузить заново.",
            )
        except PlatonusError as exc:
            await self._reply(update, "⚠️ " + h(exc))

    async def umkd_all(self, update, context):
        if not await self._require_owner(update):
            return
        try:
            records, _ = await self._materials(force=True)
            documents, warnings = await self._material_documents(records, force=True)
            await self._umkd_zip(update,context,documents,warnings)
        except PlatonusError as exc:
            await self._reply(update,'⚠️ ' + h(exc))

    async def menu(self, update, context):
        if not await self._require_owner(update):
            return
        journal = self._grade_mini_app
        title, markup = main_menu(self.academic_mode(), journal.url if journal.server else "")
        await self._reply(update, title, reply_markup=markup)

    async def schedule_menu(self, update, context):
        if not await self._require_owner(update):
            return
        title, markup = schedule_menu()
        await self._reply(update, title, reply_markup=markup)

    async def callback(self,update,context):
        if not await self._require_owner(update):
            if update.callback_query:
                await update.callback_query.answer('Нет доступа',show_alert=True)
            return
        query = update.callback_query
        parts = (query.data or '').split(':')
        await query.answer()
        try:
            if parts[0] == 'grades' and len(parts) == 2:
                return await self._grade_account(update, context, parts[1])
            if parts[0] == 'grade' and len(parts) == 4:
                return await self._grade_subject(update, context, parts[1], parts[2], parts[3])
            if parts[0]=='u':
                return await self.materials_callback(update,context,parts)
            allowed_settings = {'lesson_reminders', 'schedule_changes'}
            if parts[0]=='cfg' and len(parts)==3 and parts[1] in allowed_settings and parts[2] in {'on','off'}:
                self.storage.set_setting(parts[1],parts[2])
                return await self.settings(update,context)
            if parts[0]=='nav' and len(parts)==2:
                handlers = {'menu':self.menu,'today':self.today,'tomorrow':self.tomorrow,
                            'week':self.week,'grades':self.grades,'next':self.next_lesson,
                            'export':self.export_calendar,'settings':self.settings,'umkdall':self.umkd_all,
                            'schedule':self.schedule_menu,'exams':self.exams}
                if parts[1] in handlers:
                    return await handlers[parts[1]](update,context)
            raise ValueError('Unknown callback')
        except (ValueError,IndexError,TypeError):
            await self._reply(update,'Кнопка устарела или некорректна. Открой /menu.')
