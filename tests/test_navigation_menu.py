from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock

from platonus_bot.academic_calendar import Mode
from platonus_bot.navigation_menu import main_menu, schedule_menu
from platonus_bot.student_features import StudentFeaturesMixin


class MenuLayoutTests(TestCase):
    def test_study_and_session_show_different_first_rows(self):
        _, study = main_menu(Mode.STUDY)
        _, exams = main_menu(Mode.EXAMS, "https://example.test/platonus/")
        _, vacation = main_menu(Mode.BREAK)
        self.assertEqual([b.text for b in study.inline_keyboard[0]], ["Сегодня", "Завтра"])
        self.assertEqual([b.text for b in exams.inline_keyboard[0]], ["Экзамены", "Журнал"])
        self.assertEqual(exams.inline_keyboard[0][1].web_app.url, "https://example.test/platonus/")
        self.assertEqual([b.text for b in vacation.inline_keyboard[0]], ["Журнал", "Расписание"])
        self.assertEqual(vacation.inline_keyboard[0][0].callback_data, "nav:grades")
        _, schedule = schedule_menu()
        self.assertEqual(
            [b.callback_data for row in schedule.inline_keyboard for b in row],
            ["nav:today", "nav:tomorrow", "nav:next", "nav:week", "nav:export", "nav:menu"],
        )


class MenuCallbackTests(IsolatedAsyncioTestCase):
    async def test_new_and_existing_actions_use_the_normal_handlers(self):
        async def action(data, method):
            names = ("menu", "today", "tomorrow", "week", "grades", "next_lesson",
                     "export_calendar", "settings", "umkd_all", "schedule_menu", "exams")
            runtime = SimpleNamespace(_require_owner=AsyncMock(return_value=True),
                                      **{name: AsyncMock() for name in names})
            update = SimpleNamespace(callback_query=SimpleNamespace(data=data, answer=AsyncMock()))
            await StudentFeaturesMixin.callback(runtime, update, None)
            update.callback_query.answer.assert_awaited_once()
            getattr(runtime, method).assert_awaited_once_with(update, None)

        for data, method in [("nav:schedule", "schedule_menu"), ("nav:exams", "exams"),
                             ("nav:today", "today"), ("nav:grades", "grades")]:
            with self.subTest(button=data):
                await action(data, method)
