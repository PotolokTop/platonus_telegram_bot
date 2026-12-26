import hashlib
import json
import logging
import os
import secrets
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import TelegramError

from .formatters import h
from .grade_charts import build_grade_overview, send_grade_card, subject_title
from .grade_mini_app import grade_data
from .journal_columns import lesson_history_entry
from .platonus import PlatonusClient, PlatonusError

LOGGER = logging.getLogger(__name__)
FIELDS = ("РК 1", "РК 2", "Экзамен", "Итоговая")


def _grade_values(entries):
    values = {}
    for entry in entries:
        if entry.label in FIELDS:
            values.setdefault(entry.label, entry.value)
        elif entry.label == "Итого":
            values.setdefault("Итоговая", entry.value)
    return values


def grade_summary(entries):
    values = _grade_values(entries)
    if "Итоговая" not in values:
        try:
            if Decimal(values.get("Экзамен", "").replace(",", ".")) == 0:
                values["Экзамен"] = "0 (итог пока не выставлен)"
        except InvalidOperation:
            pass
    average = "—"
    try:
        marks = [Decimal(values[field].replace(",", ".")) for field in FIELDS[:2]]
        if all(mark.is_finite() for mark in marks):
            average = format((sum(marks) / 2).normalize(), "f")
    except (KeyError, InvalidOperation):
        pass
    return "\n".join([
        f"РК1 — {h(values.get('РК 1', '—'))}",
        f"РК2 — {h(values.get('РК 2', '—'))}",
        f"Средняя РК1 и РК2 — {h(average)}",
        f"Экзамен — {h(values.get('Экзамен', 'нет оценки'))}",
        f"Итоговая за семестр — {h(values.get('Итоговая', 'не выставлена'))}",
    ])


# Осенний семестр по опубликованному академическому календарю бакалавриата КарТУ.
CONTROL_DATES = {("2026", "1"): {1: "19–24 октября 2026", 2: "7–12 декабря 2026"}}


def _control_dates(period):
    if period is None:
        return {}
    path = Path(os.getenv("RK_CALENDAR_PATH", "/app/accounts/rk-calendar.json"))
    try:
        row = json.loads(path.read_text()).get(":".join(period), {})
        if isinstance(row, dict):
            dates = {}
            for number in (1, 2):
                if value := row.get(str(number)):
                    start, end = map(date.fromisoformat, value)
                    if start <= end:
                        dates[number] = f"{start:%d.%m.%Y}–{end:%d.%m.%Y}"
            if dates:
                return dates
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, AttributeError):
        LOGGER.warning("Некорректный календарь РК")
    return CONTROL_DATES.get(period, {})


def format_grade_history(entries, period):
    dated = sorted(
        (entry for entry in entries if lesson_history_entry(entry)),
        key=lambda entry: (entry.record_date, entry.lesson_group, entry.key),
        reverse=True,
    )
    if not dated:
        return "В истории пока нет доступных оценок с датами."
    dates = _control_dates(period)
    blocks = []
    for number in (1, 2, None):
        rows = [
            entry for entry in dated
            if (entry.rating_number if entry.rating_number in (1, 2) else None) == number
        ]
        if number is None and not rows:
            continue
        title = f"Текущие оценки к РК{number}" if number else "Оценки без номера РК"
        lines = [f"<b>{title}</b>"]
        if number in dates:
            lines.append(f"Контроль по календарю — {dates[number]}")
        for entry in rows:
            day = date.fromisoformat(entry.record_date).strftime("%d.%m")
            lesson = f" · {h(entry.lesson_group)}" if entry.lesson_group else ""
            lines.append(f"• {day} · <b>{h(entry.value)}</b>{lesson}")
        if not rows:
            lines.append("Оценок пока нет.")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


class GradeViewsMixin:
    async def _owner_journal(self):
        async with self._grade_lock:
            entries = await self.platonus.get_grades()
            if not self.platonus.grade_history_complete:
                raise PlatonusError("Журнал загрузился частично")
        subjects = {}
        for entry in entries:
            subjects.setdefault(entry.subject, []).append(entry)
        return grade_data("Мои оценки", subjects, _grade_values)

    def _student_client(self, login, password):
        cfg = self.config
        client = PlatonusClient(
            cfg.platonus_base_url, login, password, language_code=cfg.language_code,
            language_id=cfg.language_id, timeout_seconds=cfg.request_timeout_seconds,
            verify_tls=cfg.verify_tls, timezone=cfg.timezone,
        )
        client.share_request_pause(self.platonus)
        return client

    async def _verify_student_login(self, login, password):
        client = self._student_client(login, password)
        try:
            await client.login()
        finally:
            await client.close()

    async def _load_student_grades(self, account):
        client = self._student_client(account.login, account.password)
        try:
            async with self._grade_lock:
                entries = await client.get_grades()
                if not client.grade_history_complete or not client.last_academic_period:
                    raise PlatonusError("Журнал загрузился частично")
                return ":".join(client.last_academic_period), entries
        finally:
            await client.close()

    async def _student_journal(self, account):
        _, entries = await self._load_student_grades(account)
        subjects = {}
        for entry in entries:
            subjects.setdefault(entry.subject, []).append(entry)
        return grade_data(account.profile.name, subjects, _grade_values)

    def _grade_accounts(self):
        path = Path(os.getenv("STUDENT_ACCOUNTS_PATH", "/app/accounts/students.json"))
        accounts = {"main": ("Мои оценки", "", "")}
        self._grade_accounts_invalid = False
        try:
            rows = json.loads(path.read_text())
            if not isinstance(rows, list):
                raise ValueError("Ожидается массив")
        except FileNotFoundError:
            return accounts
        except (ValueError, OSError):
            LOGGER.warning("Не удалось прочитать список дополнительных аккаунтов")
            self._grade_accounts_invalid = True
            return accounts
        for index, row in enumerate(rows, 1):
            if not isinstance(row, dict) or not all(
                isinstance(row.get(field), str) and row[field].strip()
                for field in ("name", "login", "password")
            ):
                LOGGER.warning("Пропущена некорректная запись аккаунта №%s", index)
                self._grade_accounts_invalid = True
                continue
            name, login, password = row["name"].strip(), row["login"].strip(), row["password"]
            account_id = hashlib.sha256(login.encode()).hexdigest()[:20]
            accounts[account_id] = (name[:60], login, password)
        return accounts

    async def grades(self, update, context):
        if not await self._require_owner(update):
            return
        accounts = self._grade_accounts()
        if self._grade_accounts_invalid:
            await self._reply(update, "Часть аккаунтов недоступна. Проверь файл students.json на сервере.")
        if len(accounts) == 1:
            await self._grade_account(update, context, "main")
            return
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton(name, callback_data=f"grades:{key}")]
            for key, (name, _, _) in accounts.items()
        ])
        await self._reply(update, "Выбери студента", reply_markup=keyboard)

    async def _grade_account(self, update, context, account):
        info = self._grade_accounts().get(account)
        if info is None:
            await self._reply(update, "Аккаунт недоступен. Открой /grades.")
            return
        name, login, password = info
        client = self.platonus
        if account != "main":
            cfg = self.config
            client = PlatonusClient(
                cfg.platonus_base_url, login, password, language_code=cfg.language_code,
                language_id=cfg.language_id, timeout_seconds=cfg.request_timeout_seconds,
                verify_tls=cfg.verify_tls, timezone=cfg.timezone,
            )
        try:
            await self._typing(update, context)
            async with self._grade_lock:
                entries = await client.get_grades()
                period = client.last_academic_period
                complete = client.grade_history_complete
        except PlatonusError as exc:
            if account == "main":
                self.storage.set_setting("last_grade_error", str(exc))
            await self._reply(update, "⚠️ Не удалось получить оценки из Platonus.")
            return
        finally:
            if client is not self.platonus:
                await client.close()
        if account == "main":
            self.storage.set_setting("last_grade_check", self._now().isoformat())
            self.storage.delete_setting("last_grade_error")
        subjects = {}
        for entry in entries:
            subjects.setdefault(entry.subject, []).append(entry)
        view = secrets.token_hex(6)
        context.user_data[f"grades:{account}"] = (view, name, subjects, period, complete)
        names = sorted(subjects, key=str.casefold)
        buttons = [
            [InlineKeyboardButton(subject_title(subject)[:60], callback_data=f"grade:{account}:{view}:{index}")]
            for index, subject in enumerate(names)
        ]
        if self._grade_mini_app.url:
            mini_button = self._grade_mini_app.button(
                update.effective_chat.id,
                grade_data(name, {subject: subjects[subject] for subject in names}, _grade_values),
            )
            if mini_button is not None:
                buttons.insert(0, [mini_button])
        keyboard = InlineKeyboardMarkup(buttons) if buttons else None
        if self.config.rich_grade_cards:
            overview = build_grade_overview(
                name, [(subject, _grade_values(subjects[subject])) for subject in names],
                history_complete=complete,
            )
            params = {"chat_id": update.effective_chat.id, "rich_message": overview}
            if keyboard is not None:
                params["reply_markup"] = keyboard
            try:
                await context.bot.do_api_request("sendRichMessage", api_kwargs=params)
                return
            except TelegramError as exc:
                LOGGER.warning("Сводка оценок недоступна: %s", type(exc).__name__)
        sections = [f"📊 <b>{h(name)} · текущий семестр</b>"]
        if not complete:
            sections.append("Часть истории недоступна. Открой /grades ещё раз позже.")
        sections.extend(f"<b>{h(subject)}</b>\n{grade_summary(subjects[subject])}" for subject in names)
        if not names:
            sections.append("В журнале пока нет оценок.")
        await self._reply(update, "\n\n".join(sections), reply_markup=keyboard)

    async def _grade_subject(self, update, context, account, view, index):
        selected = context.user_data.get(f"grades:{account}")
        if account not in self._grade_accounts() or not selected or selected[0] != view or not index.isdecimal():
            await self._reply(update, "Кнопка устарела. Открой /grades заново.")
            return
        _, name, subjects, period, complete = selected
        names = sorted(subjects, key=str.casefold)
        if int(index) >= len(names):
            await self._reply(update, "Предмет недоступен. Открой /grades заново.")
            return
        subject = names[int(index)]
        entries = subjects[subject]
        blocks = [
            f"<b>{h(name)} · {h(subject)}</b>",
            grade_summary(entries),
            format_grade_history(entries, period),
        ]
        if not complete:
            blocks.append("Часть истории журнала недоступна. Попробуй обновить /grades позже.")
        if self.config.rich_grade_cards and complete:
            try:
                await send_grade_card(
                    context.bot, update.effective_chat.id, name, subject, entries,
                    _grade_values(entries), "\n\n".join(blocks[1:]),
                )
                return
            except TelegramError as exc:
                LOGGER.warning("Карточка оценок недоступна: %s", type(exc).__name__)
        await self._reply(update, "\n\n".join(blocks))
