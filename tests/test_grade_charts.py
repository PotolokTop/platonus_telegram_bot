from decimal import Decimal
from io import BytesIO
import unittest

from PIL import Image

from platonus_bot.grade_charts import build_grade_card, score_grade, score_value
from platonus_bot.models import GradeEntry


class GradeChartTests(unittest.TestCase):
    def test_exact_letter_boundaries(self):
        thresholds = [
            ("0", "F"), ("25", "FX"), ("50", "D"), ("55", "D+"),
            ("60", "C−"), ("65", "C"), ("70", "C+"), ("75", "B−"),
            ("80", "B"), ("85", "B+"), ("90", "A−"), ("95", "A"),
        ]
        for index, (threshold, letter) in enumerate(thresholds):
            with self.subTest(threshold=threshold):
                value = Decimal(threshold)
                self.assertEqual(score_grade(value)[0], letter)
                if index:
                    self.assertEqual(score_grade(value - Decimal("0.001"))[0], thresholds[index - 1][1])
        self.assertEqual(score_grade(Decimal("100")), ("A", "4,00"))

    def test_card_admits_zero_and_skips_nonnumeric_marks(self):
        rows = [
            GradeEntry("1", "Физика", "Дата", "0", "2026-10-01"),
            GradeEntry("2", "Физика", "Дата", "90", "2026-10-02"),
            GradeEntry("3", "Физика", "Дата", "н", "2026-10-03"),
        ]
        args = build_grade_card("Тест", "<Физика>", rows, {"Итоговая": "96,5"}, "История")
        html = args["rich_message"]["html"]
        self.assertIn("&lt;Физика&gt;", html)
        self.assertIn("<td>45</td><td>FX</td>", html)
        self.assertIn("<td>96,5</td><td>A</td>", html)
        photo = args["rich_message"]["media"][0]["media"]
        self.assertEqual(photo["media"], args["chart"].attach_uri)
        with Image.open(BytesIO(args["chart"].input_file_content)) as image:
            self.assertEqual(image.format, "PNG")

    def test_unpublished_final_is_not_zero(self):
        args = build_grade_card("Тест", "Физика", [], {}, "История")
        self.assertNotIn("chart", args)
        self.assertIn("Итоговая из Platonus</td><td>—", args["rich_message"]["html"])
        for raw in (None, "NaN", "-1", "100.01"):
            self.assertIsNone(score_value(raw))
