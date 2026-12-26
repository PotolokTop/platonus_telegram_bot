import unittest

from platonus_bot.grade_views import _grade_values, format_grade_history, grade_data
from platonus_bot.platonus import extract_dated_marks


class JournalDisplayTests(unittest.TestCase):
    def test_control_totals_do_not_duplicate_lesson_marks(self):
        cells = [
            dict(MarkType=kind, MarkDate=dict(Year=2026, Month=12, Day=15),
                 RatingNumber=rk, Mark=80 + kind)
            for rk in (1, 2) for kind in (1, 2)
        ]
        entries = extract_dated_marks(
            [{"Name": "Demo-L", "Marks": {"12": {"Marks": {"15": cells}}}}],
            "Demo", "test",
        )
        self.assertEqual(len(entries), 4)
        data = grade_data("Demo", {"Demo": entries}, _grade_values)
        history = data["subjects"][0]["history"]
        self.assertEqual(sorted(row["rating"] for row in history), [1, 2])
        self.assertTrue(all(float(row["mark"]) == 81 for row in history))
        self.assertEqual(format_grade_history(entries, None).count("15.12"), 2)
