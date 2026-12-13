from __future__ import annotations

import asyncio
import hmac
import logging
import os
import sys
from datetime import date, datetime, time, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from telegram import BotCommand, Update
from telegram.error import TelegramError
from telegram.constants import ChatAction, ChatType, ParseMode
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes
from telegram.request import HTTPXRequest

from .academic_calendar import AcademicCalendar, AcademicCalendarMixin, Mode, day_notice
from .config import Config, ConfigError, PROJECT_DIR
from .formatters import (
    format_date,
    format_day_schedule,
    format_grades,
    format_week_schedule,
    h,
    split_html,
)
from .grade_mini_app import GradeMiniApp
from .grade_views import GradeViewsMixin
from .journal_access import JournalAccess
from .help_message import help_content, help_keyboard
from .semester import SemesterMixin
from .exam_message import exam_content
from .student_grade_monitor import StudentGradeMonitor
from .student_features import StudentFeaturesMixin
from .models import GradeChange, GradeEntry
from .platonus import PlatonusClient, PlatonusError
from .storage import Storage, utc_now_text


LOGGER = logging.getLogger(__name__)


class BotRuntime(AcademicCalendarMixin, GradeViewsMixin, SemesterMixin, StudentFeaturesMixin):
    def __init__(self, config: Config) -> None:
        self.config = config
        calendar_path = os.getenv("ACADEMIC_CALENDAR_PATH")
        self.academic_calendar = AcademicCalendar.load(calendar_path) if calendar_path else None
        self.storage = Storage(config.database_path)
        if config.owner_chat_id is not None:
            self.storage.set_setting("owner_chat_id", str(config.owner_chat_id))
        self.platonus = PlatonusClient(
            config.platonus_base_url,
            config.platonus_login,
            config.platonus_password,
            language_code=config.language_code,
            language_id=config.language_id,
            timeout_seconds=config.request_timeout_seconds,
            verify_tls=config.verify_tls,
            timezone=config.timezone,
        )
        self._grade_mini_app = GradeMiniApp(
            os.getenv("GRADE_MINI_APP_URL", ""), config.telegram_bot_token, self.owner_chat_id,
            shared_url=os.getenv("GRADE_SHARED_MINI_APP_URL", ""),
        )
        self._grade_lock = asyncio.Lock()
        self._grade_delivery_lock = asyncio.Lock()
        self._student_monitor = None
        self._exam_lock = asyncio.Lock()
        self._schedule_lock = asyncio.Lock()

    def owner_chat_id(self) -> int | None:
        return self.config.owner_chat_id or self.storage.get_owner_chat_id()

    def _configure_journal_access(self):
        key_path = os.getenv("STUDENT_ACCOUNTS_KEY_FILE")
        owner = self.owner_chat_id()
        if key_path and owner is not None and self._grade_mini_app.accounts is None:
            self._grade_mini_app.accounts = JournalAccess.from_key_file(
                key_path, self.config.database_path, owner, self._verify_student_login, self._student_journal,
            )
            accounts = self._grade_mini_app.accounts.storage
            accounts.enroll_existing_monitors()
            self._student_monitor = StudentGradeMonitor(
                accounts, self._load_student_grades, self._send, minutes=self.config.grade_check_minutes,
            )

    async def post_init(self, application: Application) -> None:
        await application.bot.set_my_commands(
            [
                BotCommand("today", "расписание на сегодня"),
                BotCommand("tomorrow", "расписание на завтра"),
                BotCommand("week", "расписание текущей недели"),
                BotCommand("grades", "оценки за текущий семестр"),
                BotCommand("exams", "расписание экзаменов"),
                BotCommand("check", "проверить новые оценки сейчас"),
                BotCommand("status", "состояние бота"),
                BotCommand("help", "список команд"),
                BotCommand("menu", "меню с кнопками"),
                BotCommand("umkd", "скачать материалы по предмету"),
                BotCommand("umkdall", "все PDF семестра в ZIP"),
                BotCommand("next", "ближайшая пара"),
                BotCommand("export", "расписание в календарь"),
                BotCommand("settings", "настройки напоминаний"),
            ]
        )
        queue = application.job_queue
        if queue is None:
            raise RuntimeError(
                "Не установлен JobQueue. Установите зависимости из requirements.txt."
            )
        zone = self.config.timezone
        queue.run_daily(
            self.scheduled_day,
            time=time(hour=7, minute=0, tzinfo=zone),
            data={"target": "today", "label": "Сегодня"},
            name="schedule_morning_today",
        )
        queue.run_daily(
            self.scheduled_day,
            time=time(hour=18, minute=0, tzinfo=zone),
            data={"target": "tomorrow", "label": "Завтра"},
            name="schedule_evening_tomorrow",
        )
        queue.run_repeating(
            self.scheduled_grade_check,
            interval=timedelta(minutes=self.config.grade_check_minutes),
            first=20,
            name="grade_monitor",
        )
        queue.run_repeating(
            self.scheduled_student_grades, interval=300, first=100, name="student_grade_monitor",
            job_kwargs={"max_instances": 1, "coalesce": True},
        )
        queue.run_repeating(self.scheduled_lessons, interval=15, first=1,
                            name="lesson_reminders", job_kwargs={"max_instances":1, "coalesce":True})
        queue.run_repeating(self.refresh_semester, interval=timedelta(hours=6), first=5,
                            name="semester_backup")
        queue.run_repeating(self.scheduled_exams, interval=60, first=10,
                            name="exam_reminders")
        self._configure_journal_access()
        self._grade_mini_app.set_owner_provider(self._owner_journal)
        self._grade_mini_app.start()
        await self._grade_mini_app.install_menu(application.bot)
        LOGGER.info("Бот запущен, часовой пояс: %s", self.config.timezone_name)

    async def post_shutdown(self, application: Application) -> None:
        await asyncio.to_thread(self._grade_mini_app.stop)
        await self.platonus.close()
        self.storage.close()

    async def _send(self, bot: Any, chat_id: int, text: str) -> None:
        for chunk in split_html(text):
            await bot.send_message(
                chat_id=chat_id,
                text=chunk,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )

    async def _reply(self, update: Update, text: str, reply_markup=None) -> None:
        if update.effective_message is None:
            return
        chunks = split_html(text)
        for index, chunk in enumerate(chunks):
            await update.effective_message.reply_text(
                chunk,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=reply_markup if index == len(chunks) - 1 else None,
            )

    async def _typing(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_chat:
            await context.bot.send_chat_action(
                chat_id=update.effective_chat.id,
                action=ChatAction.TYPING,
            )

    async def _require_owner(self, update: Update) -> bool:
        chat = update.effective_chat
        owner = self.owner_chat_id()
        if chat is None or owner is None or chat.type != ChatType.PRIVATE or chat.id != owner:
            if update.effective_message:
                await update.effective_message.reply_text("Доступ к боту не настроен.")
            return False
        return True

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat = update.effective_chat
        if chat is None or chat.type != ChatType.PRIVATE:
            await self._reply(update, "Настройка доступна только в личном чате с ботом.")
            return

        owner = self.owner_chat_id()
        if owner is not None and owner != chat.id:
            access = self._grade_mini_app.accounts
            if access is not None and access.allowed(chat.id):
                await self._grade_mini_app.install_menu(context.bot, chat.id)
                await self._reply(update, "Открой «Журнал» рядом с полем ввода, чтобы привязать Platonus.")
            else:
                await self._reply(update, "Этот бот уже привязан к владельцу.")
            return

        if owner is None and not self.config.bind_code:
            await self._reply(update, "Владелец ещё не настроен. Укажи OWNER_CHAT_ID или BOT_BIND_CODE на сервере.")
            return

        if owner is None and self.config.bind_code:
            supplied = context.args[0] if context.args else ""
            if not hmac.compare_digest(supplied, self.config.bind_code):
                await self._reply(
                    update,
                    "Нужен код привязки: <code>/start ВАШ_КОД</code>",
                )
                return

        if not self.storage.bind_owner(chat.id):
            await self._reply(update, "Этот бот уже привязан к другому чату.")
            return

        self._configure_journal_access()
        await self._grade_mini_app.install_menu(context.bot)
        await self._reply(
            update,
            "✅ <b>Бот привязан</b>\n\n"
            "В 18:00 отправлю расписание на завтра, в 07:00 повторю "
            "расписание на сегодня. Оценки проверяю автоматически.\n\n"
            "Напомню о парах за 15, 10 и 5 минут. Расписание воскресенья не рассылается.\n"
            "Откройте /menu: УМКД, ближайшая пара, календарь и настройки.",
        )
        if context.job_queue:
            context.job_queue.run_once(
                self.scheduled_grade_check,
                when=2,
                name=f"initial_grade_snapshot_{chat.id}",
            )

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._require_owner(update):
            return
        rich, plain = help_content(
            mini_app=self._grade_mini_app.server is not None,
            extra_materials=True,
            exam_changes=True,
            calendar=self.academic_calendar is not None,
            shared_accounts=self._grade_mini_app.accounts is not None,
        )
        keyboard = help_keyboard()
        try:
            await context.bot.do_api_request(
                "sendRichMessage", api_kwargs={
                    "chat_id": update.effective_chat.id,
                    "rich_message": {"html": rich},
                    "reply_markup": keyboard,
                },
            )
        except TelegramError as exc:
            LOGGER.warning("Rich-помощь недоступна: %s", type(exc).__name__)
            await self._reply(update, plain, reply_markup=keyboard)

    def _with_schedule_source(self, text, backup_at, *, week=False):
        if backup_at is None:
            return text
        source = "⚠️ Сохранённое расписание"
        if backup_at:
            label = "самые ранние данные от" if week else "данные от"
            source += f" · {label} {h(self._local_time(backup_at))}"
        return f"{source}\n\n{text}"

    async def _day_command(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        target: date,
        label: str,
    ) -> None:
        if not await self._require_owner(update):
            return
        mode = self.academic_mode(target)
        if mode in (Mode.EXAMS, Mode.ATTESTATION):
            await self._exam_command(update, context, target=target)
            return

        notice = day_notice(mode)
        if notice:
            date_label = h(format_date(target, with_weekday=False))
            await self._reply(update, f"<b>{label} · {date_label}</b>\n\n{notice}")
            return
        await self._typing(update, context)
        try:
            async with self._schedule_lock:
                schedule = await self._day_with_backup(target)
                title = f"{label} — {format_date(target)}"
                message = self._with_schedule_source(format_day_schedule(schedule, title=title), schedule.backup_at)
            await self._reply(update, message)
        except PlatonusError as exc:
            self.storage.set_setting("last_schedule_error", str(exc))
            await self._reply(update, f"⚠️ {h(exc)}")

    async def today(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        now = self._now().date()
        await self._day_command(update, context, now, "Сегодня")

    async def tomorrow(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        target = self._now().date() + timedelta(days=1)
        await self._day_command(update, context, target, "Завтра")

    async def week(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._require_owner(update):
            return
        target = self._now().date()
        monday = target - timedelta(days=target.weekday())
        study_days, exam_days = [], []
        for weekday in range(1, 8):
            day = monday + timedelta(days=weekday - 1)
            mode = self.academic_mode(day)
            if mode in (None, Mode.STUDY):
                study_days.append(weekday)
            elif mode in (Mode.EXAMS, Mode.ATTESTATION):
                exam_days.append(day)
        if not study_days and not exam_days:
            await self._reply(update, day_notice(self.academic_mode(target)))
            return
        if study_days:
            await self._typing(update, context)
            try:
                async with self._schedule_lock:
                    schedule = await self._week_with_backup(target)
                text = format_week_schedule(schedule, weekdays=study_days)
                await self._reply(update, self._with_schedule_source(text, schedule.backup_at, week=True))
            except PlatonusError as exc:
                self.storage.set_setting("last_schedule_error", str(exc))
                await self._reply(update, f"⚠️ {h(exc)}")
        if exam_days:
            await self._exam_command(update, context, exam_days=tuple(exam_days))

    async def exams(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._require_owner(update):
            return
        await self._exam_command(update, context)

    async def _exam_command(self, update, context, *, target=None, exam_days=(), nearest=False):
        await self._typing(update, context)
        try:
            exams, backup_at = await self._exams_with_backup(with_source=True, reuse_recent=True)
            now = self._now()
            source = self._local_time(backup_at) if backup_at else backup_at
            rich, plain = exam_content(exams, now, source, target=target, exam_days=exam_days, nearest=nearest)
            try:
                await context.bot.do_api_request("sendRichMessage", api_kwargs={
                    "chat_id": update.effective_chat.id,
                    "rich_message": {"html": rich},
                })
            except TelegramError as exc:
                LOGGER.warning("Rich-расписание экзаменов недоступно: %s", type(exc).__name__)
                await self._reply(update, plain)
        except PlatonusError as exc:
            await self._reply(update, f"⚠️ {h(exc)}")

    async def _check_grades(self, *, chat_id=None) -> tuple[bool, list[GradeChange], list[GradeEntry]]:
        async with self._grade_lock:
            entries = await self.platonus.get_grades()
            if not self.platonus.grade_history_complete:
                raise PlatonusError("История оценок загрузилась частично. Снимок журнала сохранён.")
            period = self.platonus.last_academic_period
            period_text = ":".join(period) if period else "unknown"
            same_period = self.storage.get_setting("grade_period") == period_text
            if same_period and not entries and self.storage.grade_snapshot_count():
                raise PlatonusError("Журнал неожиданно пуст. Снимок журнала сохранён.")
            initialized, changes = self.storage.compare_and_store_grades(
                entries, chat_id=chat_id, period=period_text
            )
            self.storage.set_setting("last_grade_check", utc_now_text())
            self.storage.delete_setting("last_grade_error")
            return initialized, changes, entries

    async def check(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._require_owner(update):
            return
        await self._typing(update, context)
        try:
            owner = self.owner_chat_id()
            async with self._grade_delivery_lock:
                initialized, changes, entries = await self._check_grades(chat_id=owner)
                if changes:
                    await self._deliver_grade_notifications(context, owner)
                    return
            if not initialized:
                text = f"✅ Базовый снимок журнала сохранен: {len(entries)} значений."
            else:
                text = "✅ Новых или измененных оценок нет."
            await self._reply(update, text)
        except PlatonusError as exc:
            self.storage.set_setting("last_grade_error", str(exc))
            await self._reply(update, f"⚠️ {h(exc)}")

    def _local_time(self, raw: str | None) -> str:
        if not raw:
            return "еще не выполнялась"
        try:
            parsed = datetime.fromisoformat(raw)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            local = parsed.astimezone(self.config.timezone)
            return local.strftime("%d.%m.%Y %H:%M")
        except ValueError:
            return raw

    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._require_owner(update):
            return
        grade_error = self.storage.get_setting("last_grade_error")
        schedule_error = self.storage.get_setting("last_schedule_error")
        lines = [
            "✅ <b>Бот работает</b>",
            f"Часовой пояс: <code>{h(self.config.timezone_name)}</code>",
            "Расписание: 18:00 на завтра; 07:00 на сегодня, без расписания воскресенья",
            "Пары: напоминания 15/10/5 минут; настройки /settings",
            "Проверка расписания: каждые 5 минут в дни занятий",
            f"Последняя ошибка напоминаний: {h(self.storage.get_setting('last_reminder_error') or 'нет')}",
            f"Проверка оценок: каждые {self.config.grade_check_minutes} мин.",
            (
                "Последняя проверка оценок: "
                f"{h(self._local_time(self.storage.get_setting('last_grade_check')))}"
            ),
            (
                "Последняя проверка расписания: "
                f"{h(self._local_time(self.storage.get_setting('last_schedule_check')))}"
            ),
        ]
        snapshot = self.storage.json_get("semester_schedule") or {}
        lines.append(f"Копия семестра: {h(self._local_time(snapshot.get('updated')))}")
        lines.append(f"Последнее обновление экзаменов: {h(self._local_time(self.storage.get_setting('last_exam_check')))}")
        if self.storage.get_setting("schedule_source") == "backup":
            lines.append("Platonus недоступен. Использую сохранённое расписание, если оно есть.")
        if reminder_error := self.storage.get_setting("exam_reminder_error"):
            lines.append(f"⚠️ Напоминания об экзаменах: {h(reminder_error)}")
        if exam_error := self.storage.get_setting("last_exam_error"):
            lines.append(f"⚠️ Экзамены: {h(exam_error)}")
        if backup_error := self.storage.get_setting("semester_backup_error"):
            lines.append(f"⚠️ Копия семестра: {h(backup_error)}")
        if delivery_error := self.storage.get_setting("last_grade_delivery_error"):
            lines.append(f"⚠️ {h(delivery_error)}")
        if grade_error:
            lines.append(f"⚠️ Журнал: {h(grade_error)}")
        if schedule_error:
            lines.append(f"⚠️ Расписание: {h(schedule_error)}")
        await self._reply(update, "\n".join(lines))

    async def scheduled_day(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        owner = self.owner_chat_id()
        if owner is None:
            return
        now = datetime.now(self.config.timezone).date()
        job_data = context.job.data if context.job else {}
        tomorrow = isinstance(job_data, dict) and job_data.get("target") == "tomorrow"
        target = now + timedelta(days=1) if tomorrow else now
        if self.academic_mode(now) not in (None, Mode.STUDY):
            return
        if self.academic_mode(target) not in (None, Mode.STUDY):
            return
        label = "Завтра" if tomorrow else "Сегодня"
        if target.weekday() == 6:
            return
        try:
            async with self._schedule_lock:
                schedule = await self._day_with_backup(target, today=now)
                title = f"{label} — {format_date(target)}"
                message = self._with_schedule_source(format_day_schedule(schedule, title=title), schedule.backup_at)
            await self._send(context.bot, owner, message)
        except PlatonusError as exc:
            LOGGER.warning("Не удалось отправить расписание: %s", exc)
            self.storage.set_setting("last_schedule_error", str(exc))
            await self._send(context.bot, owner, f"⚠️ Не удалось получить расписание: {h(exc)}")

    async def _deliver_grade_notifications(self, context, owner):
        for notification_id, text in self.storage.pending_grade_notifications(owner):
            await self._send(context.bot, owner, text)
            self.storage.mark_grade_notification_sent(notification_id)

    async def scheduled_student_grades(self, context):
        if self._student_monitor is None or self.academic_mode() in (Mode.BREAK, Mode.UNKNOWN):
            return
        await self._student_monitor.tick(context.bot)

    async def scheduled_grade_check(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        if self.academic_mode() in (Mode.BREAK, Mode.UNKNOWN):
            return
        owner = self.owner_chat_id()
        if owner is None:
            return
        async with self._grade_delivery_lock:
            try:
                await self._check_grades(chat_id=owner)
            except PlatonusError as exc:
                LOGGER.warning("Проверка оценок не выполнена: %s", exc)
                self.storage.set_setting("last_grade_error", str(exc))
            try:
                await self._deliver_grade_notifications(context, owner)
            except Exception:
                LOGGER.exception("Уведомление об оценках осталось в очереди")
                self.storage.set_setting("last_grade_delivery_error", "Ошибка доставки оценок. Повтор при следующей проверке.")
                return
            self.storage.delete_setting("last_grade_delivery_error")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    LOGGER.error("Необработанная ошибка Telegram-бота", exc_info=context.error)


def configure_logging() -> None:
    log_dir = PROJECT_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = RotatingFileHandler(
        log_dir / "bot.log",
        maxBytes=2_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    root.addHandler(file_handler)
    root.addHandler(stream_handler)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def build_application(config: Config) -> Application:
    runtime = BotRuntime(config)
    request = HTTPXRequest(
        connect_timeout=15,
        read_timeout=30,
        write_timeout=30,
        httpx_kwargs={"trust_env": False},
    )
    updates_request = HTTPXRequest(
        connect_timeout=15,
        read_timeout=40,
        write_timeout=30,
        httpx_kwargs={"trust_env": False},
    )
    application = (
        Application.builder()
        .token(config.telegram_bot_token)
        .request(request)
        .get_updates_request(updates_request)
        .post_init(runtime.post_init)
        .post_shutdown(runtime.post_shutdown)
        .build()
    )
    application.add_handler(CommandHandler("start", runtime.start))
    application.add_handler(CommandHandler("help", runtime.help))
    application.add_handler(CommandHandler("today", runtime.today))
    application.add_handler(CommandHandler("tomorrow", runtime.tomorrow))
    application.add_handler(CommandHandler("week", runtime.week))
    application.add_handler(CommandHandler("grades", runtime.grades))
    application.add_handler(CommandHandler("exams", runtime.exams))
    application.add_handler(CommandHandler("check", runtime.check))
    application.add_handler(CommandHandler("status", runtime.status))
    for command, handler in [('menu',runtime.menu),('umkd',runtime.umkd),
                             ('umkdall',runtime.umkd_all),('next',runtime.next_lesson),
                             ('export',runtime.export_calendar),('settings',runtime.settings)]:
        application.add_handler(CommandHandler(command, handler))
    application.add_handler(CallbackQueryHandler(runtime.callback))
    application.add_error_handler(error_handler)
    return application


def main() -> None:
    configure_logging()
    try:
        config = Config.from_env()
        application = build_application(config)
    except ConfigError as exc:
        LOGGER.error("Ошибка настройки: %s", exc)
        raise SystemExit(2) from exc
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )
