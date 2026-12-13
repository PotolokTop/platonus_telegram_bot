"""One-at-a-time grade monitoring for invited students."""

from dataclasses import dataclass, field, replace
import logging
import time

from telegram.error import Forbidden, TelegramError

from .formatters import format_grade_changes, split_html
from .models import GradeChange, GradeEntry
from .platonus import PlatonusError

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class StudentMonitorState:
    due: float = 0
    period: str = ""
    entries: tuple[GradeEntry, ...] = field(default=(), repr=False)
    pending: tuple[str, ...] = field(default=(), repr=False)


def updated_snapshot(state, period, entries, due):
    if state.period == period and state.entries and not entries:
        return replace(state, due=due)
    changes = []
    if state.period == period and state.period:
        previous = {entry.key: entry for entry in state.entries}
        for entry in entries:
            old = previous.pop(entry.key, None)
            if old is None or entry.value != old.value:
                changes.append(GradeChange(entry, old.value if old else None))
        changes.extend(GradeChange(entry, entry.value, removed=True) for entry in previous.values())
    pending = tuple(split_html(format_grade_changes(changes))) if changes else ()
    return StudentMonitorState(due, period, tuple(entries), pending)


class StudentGradeMonitor:
    def __init__(self, accounts, load_grades, send, minutes=60, now=time.time):
        self.accounts = accounts
        self.load_grades = load_grades
        self.send = send
        self.interval = max(60, minutes) * 60
        self.now = now

    async def tick(self, bot):
        candidate = self.accounts.next_monitor(self.now())
        if candidate is None:
            return
        account, state = candidate
        if not state.pending:
            try:
                period, entries = await self.load_grades(account)
            except PlatonusError as exc:
                LOGGER.warning("Проверка журнала приглашённого отложена: %s", type(exc).__name__)
                self.accounts.save_monitor(account, replace(state, due=self.now() + self.interval))
                return
            state = updated_snapshot(state, period, entries, self.now() + self.interval)
            if not self.accounts.save_monitor(account, state):
                return

        student = account.profile.telegram_id
        while state.pending:
            if self.accounts.for_viewer(student, student) != account:
                return
            try:
                await self.send(bot, student, state.pending[0])
            except Forbidden:
                self.accounts.save_monitor(account, replace(state, due=self.now() + self.interval))
                return
            except TelegramError as exc:
                LOGGER.warning("Личное уведомление осталось в очереди: %s", type(exc).__name__)
                self.accounts.save_monitor(account, replace(state, due=self.now() + 300))
                return
            remaining = state.pending[1:]
            due = state.due if remaining else max(state.due, self.now() + self.interval)
            state = replace(state, pending=remaining, due=due)
            if not self.accounts.save_monitor(account, state):
                return
