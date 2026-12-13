from datetime import date
from unittest import TestCase

from platonus_bot.academic_calendar import AcademicCalendar, Mode, Period


class AcademicCalendarTests(TestCase):
    def test_transitions_include_preparation_without_skipping_practice(self):
        def day(value):
            return date.fromisoformat(value)

        calendar = AcademicCalendar(tuple(
            Period(day(start), day(end), mode)
            for start, end, mode in [
                ("2026-12-07", "2026-12-14", Mode.STUDY),
                ("2026-12-14", "2027-01-04", Mode.EXAMS),
                ("2027-01-04", "2027-01-25", Mode.BREAK),
                ("2027-01-25", "2027-05-03", Mode.STUDY),
                ("2027-05-03", "2027-05-10", Mode.EXAMS),
                ("2027-05-10", "2027-06-14", Mode.PRACTICE),
                ("2027-06-14", "2027-07-05", Mode.ATTESTATION),
            ]
        ))
        cases = {
            "2026-12-13": Mode.STUDY,
            "2026-12-14": Mode.EXAMS,
            "2027-01-03": Mode.EXAMS,
            "2027-01-04": Mode.BREAK,
            "2027-01-17": Mode.BREAK,
            "2027-01-18": Mode.PREPARATION,
            "2027-01-24": Mode.PREPARATION,
            "2027-01-25": Mode.STUDY,
            "2027-05-10": Mode.PRACTICE,
            "2027-06-14": Mode.ATTESTATION,
            "2027-07-05": Mode.UNKNOWN,
        }
        for value, mode in cases.items():
            with self.subTest(day=value):
                self.assertEqual(calendar.mode_on(day(value)), mode)
        self.assertEqual(calendar.next_study_start(day("2027-01-18")), day("2027-01-25"))
