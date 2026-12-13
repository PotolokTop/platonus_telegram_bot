from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from cryptography.fernet import Fernet
from telegram.error import NetworkError

from platonus_bot.models import GradeEntry
from platonus_bot.platonus import PlatonusError
from platonus_bot.student_accounts import StudentAccounts
from platonus_bot.student_grade_monitor import StudentGradeMonitor


class StudentGradeMonitorTests(IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "accounts.sqlite"
        self.key = Fernet.generate_key()
        self.accounts = StudentAccounts(self.path, self.key, 100)
        self.accounts.invite(100, 200, "Тест")
        self.accounts.link(200, "demo", "synthetic")
        self.now = 10.0
        self.entry = GradeEntry("one", "Название предмета", "Оценка", "80")

    def monitor(self, load, send):
        return StudentGradeMonitor(self.accounts, load, send, now=lambda: self.now)

    async def test_initial_silent_change_delivered_only_to_student_and_retried(self):
        updated = GradeEntry("one", "Название предмета", "Оценка", "95")
        load = AsyncMock(side_effect=[("term1", [self.entry]), ("term1", [updated])])
        send = AsyncMock(side_effect=[NetworkError("test"), None])
        monitor = self.monitor(load, send)
        await monitor.tick(None)
        send.assert_not_awaited()
        self.now += 3599
        await monitor.tick(None)
        load.assert_awaited_once()
        self.now += 1
        await monitor.tick(None)
        self.assertEqual(send.await_args.args[1], 200)
        self.assertIn("80 → <b>95</b>", send.await_args.args[2])
        self.assertNotIn("Название предмета".encode(), self.path.read_bytes())
        self.accounts = StudentAccounts(self.path, self.key, 100)
        monitor = self.monitor(load, send)
        self.now += 300
        await monitor.tick(None)
        self.assertEqual(send.await_count, 2)
        self.assertEqual(load.await_count, 2)
        self.assertIsNone(self.accounts.next_monitor(self.now))

    async def test_partial_journal_and_term_transition_are_silent(self):
        load = AsyncMock(side_effect=[
            ("term1", [self.entry]), PlatonusError("partial"), ("term1", []), ("term2", [self.entry]),
        ])
        send = AsyncMock()
        monitor = self.monitor(load, send)
        for _ in range(4):
            await monitor.tick(None)
            self.now += 3600
        send.assert_not_awaited()

    async def test_block_discards_work_in_flight(self):
        async def blocked(_):
            self.accounts.block(100, 200)
            self.accounts.invite(100, 200, "Тест")
            self.accounts.link(200, "demo", "synthetic")
            return "term1", [self.entry]

        send = AsyncMock()
        await self.monitor(blocked, send).tick(None)
        _, next_state = self.accounts.next_monitor(self.now)
        self.assertFalse(next_state.entries)
        send.assert_not_awaited()
