from decimal import Decimal
from io import BytesIO
import unittest

from PIL import Image

from platonus_bot.grade_charts import build_grade_card, build_grade_overview, score_grade, score_value, subject_title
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
        args = build_grade_card("Тест", "<Физика>", rows, {"Итоговая": "96,5"}, "История", animate=False)
        html = args["rich_message"]["html"]
        self.assertIn("&lt;Физика&gt;", html)
        self.assertIn("<td>45</td><td>FX</td>", html)
        self.assertIn("<td>96,5</td><td>A</td>", html)
        photo = args["rich_message"]["media"][0]["media"]
        self.assertEqual(photo["media"], args["chart"].attach_uri)
        with Image.open(BytesIO(args["chart"].input_file_content)) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.getpixel((0, 0)), (16, 18, 24))
            self.assertEqual(image.getpixel((246, 170)), (16, 18, 24))
        self.assertLess(html.index("<img"), html.index("<h2>"))

    def test_strip_only_course_code_suffixes(self):
        self.assertEqual(subject_title("Программирование для IoT(IoTB 4222-8-L)"), "Программирование для IoT")
        self.assertEqual(subject_title("Программирование RIS-04asb"), "Программирование")
        self.assertEqual(subject_title("Физика (на английском языке)"), "Физика (на английском языке)")

    def test_unpublished_final_is_not_zero(self):
        args = build_grade_card("Тест", "Физика", [], {}, "История")
        self.assertEqual(args["rich_message"]["media"][0]["media"]["type"], "photo")
        self.assertIn("Итоговая из Platonus</td><td>—", args["rich_message"]["html"])
        for raw in (None, "NaN", "-1", "100.01"):
            self.assertIsNone(score_value(raw))

    def test_overview_keeps_missing_marks_out_of_averages(self):
        rows = [
            ("<Тест>(BKT 4302-13--L)", {"РК 1": "95", "Экзамен": "0"}),
            ("Алгебра", {"РК 1": "90", "РК 2": "96", "Экзамен": "0", "Итоговая": "90"}),
        ]
        html = build_grade_overview("Мои оценки", rows)["html"]
        self.assertIn("&lt;Тест&gt;", html)
        self.assertNotIn("BKT", html)
        self.assertIn("93 из 100 · предметов: 1 из 2", html)
        self.assertIn("Итоги выставлены</b> · 1 из 2", html)
        self.assertIn("95 / —</td><td>—</td><td>— / —", html)
        self.assertIn("0 / <b>90 A−</b>", html)

    def test_rk_and_exam_generate_an_animation(self):
        values = {"РК 1": "69.5", "РК 2": "95", "Экзамен": "0"}
        args = build_grade_card("Тест", "Физика", [], values, "История")
        rich = args["rich_message"]
        self.assertEqual(rich["media"][0]["media"]["type"], "animation")
        self.assertIn("РК1</td><td>69,5</td>", rich["html"])
        self.assertIn("Экзамен</td><td>—</td>", rich["html"])
        with Image.open(BytesIO(args["chart"].input_file_content)) as image:
            self.assertEqual(image.format, "GIF")
            self.assertGreater(image.n_frames, 1)
            first = image.convert("RGB")
            image.seek(image.n_frames - 1)
            self.assertNotEqual(first.tobytes(), image.convert("RGB").tobytes())
