import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

from platonus_bot.application import BotRuntime
from platonus_bot.config import Config
from platonus_bot.models import Exam
from platonus_bot.platonus import PlatonusError


class ExamRequestReuseTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config = Config("https://example.invalid", "demo", "demo", "123:TEST", 123, None,
                        "Asia/Almaty", 60, "ru", 1, Path(directory.name) / "state.db", 30, True)
        self.runtime = BotRuntime(config)
        self.addAsyncCleanup(self.runtime.platonus.close)
        self.addCleanup(self.runtime.storage.close)
        self.now = datetime(2026, 12, 13, 12, tzinfo=ZoneInfo("Asia/Almaty"))
        self.runtime._now = lambda: self.now
        self.runtime.platonus.last_exam_period = ("2026", "1")
        self.exam = Exam("ИС", "2026-12-14", "10:00", "305")

    async def test_concurrent_readers_reuse_one_request_and_scheduled_check_refreshes(self):
        runtime = self.runtime
        runtime.platonus.get_exams = AsyncMock(return_value=[self.exam])
        results = await asyncio.gather(*(
            runtime._exams_with_backup(with_source=True, reuse_recent=True) for _ in range(10)
        ))
        self.assertEqual(results, [([self.exam], None)] * 10)
        runtime.platonus.get_exams.assert_awaited_once()
        await runtime._exams_with_backup()
        self.assertEqual(runtime.platonus.get_exams.await_count, 2)
        self.now += timedelta(seconds=45)
        await runtime._exams_with_backup(reuse_recent=True)
        self.assertEqual(runtime.platonus.get_exams.await_count, 3)

    async def test_failure_keeps_backup_label_and_a_new_term_forces_refresh(self):
        runtime = self.runtime
        runtime.platonus.get_exams = AsyncMock(side_effect=([self.exam], PlatonusError("offline"), []))
        await runtime._exams_with_backup()
        exams, backup = await runtime._exams_with_backup(with_source=True)
        self.assertEqual(exams, [self.exam])
        self.assertIsNotNone(backup)
        runtime.platonus.last_exam_period = ("2026", "2")
        self.assertEqual(await runtime._exams_with_backup(reuse_recent=True), [])
        self.assertEqual(runtime.platonus.get_exams.await_count, 3)
