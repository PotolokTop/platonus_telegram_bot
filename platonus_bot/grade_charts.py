"""Subject grade cards for the experimental Rich Messages view."""

from colorsys import hsv_to_rgb
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont
from telegram import InputFile

from .formatters import h

# Table 1 of KarTU's academic policy, 30 June 2026. Compare the original score.
GRADE_SCALE = (
    (95, "A", "4,00"), (90, "A−", "3,67"), (85, "B+", "3,33"),
    (80, "B", "3,00"), (75, "B−", "2,67"), (70, "C+", "2,33"),
    (65, "C", "2,00"), (60, "C−", "1,67"), (55, "D+", "1,33"),
    (50, "D", "1,00"), (25, "FX", "0,50"), (0, "F", "0,00"),
)


def score_value(raw):
    try:
        value = Decimal(str(raw).strip().replace(",", "."))
    except InvalidOperation:
        return None
    return value if value.is_finite() and 0 <= value <= 100 else None


def score_text(value):
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_DOWN), "f").rstrip("0").rstrip(".").replace(".", ",")


def score_grade(value):
    return next((letter, gpa) for threshold, letter, gpa in GRADE_SCALE if value >= threshold)


def _score_color(score):
    return tuple(round(c * 255) for c in hsv_to_rgb(float(score) / 100 * 0.35, 0.76, 0.77))


def _chart(scores):
    width = 700
    image = Image.new("RGB", (width, 330), "#f4f7fa")
    draw = ImageDraw.Draw(image)
    number_font = ImageFont.load_default(size=52)
    grade_font = ImageFont.load_default(size=28)
    for index, score in enumerate(scores, 1):
        x = width * index // (len(scores) + 1)
        y, radius, ring_width = 163, 115, 20
        box = (x - radius, y - radius, x + radius, y + radius)
        color = _score_color(score)
        draw.arc(box, 0, 360, fill="#dce3eb", width=ring_width)
        if score:
            draw.arc(box, -90, -90 + float(score) * 3.6, fill=color, width=ring_width)
        letter, _ = score_grade(score)
        draw.text((x, y - 17), score_text(score), font=number_font, anchor="mm", fill="#172b42")
        draw.text((x, y + 38), f'{letter.replace("−", "-")}  /  100', font=grade_font, anchor="mm", fill=color)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def build_grade_card(student, subject, entries, values, history):
    marks = [
        value for entry in entries
        if entry.record_date and (value := score_value(entry.value)) is not None
    ]
    current = sum(marks) / len(marks) if marks else None
    final = score_value(values.get("Итоговая"))
    metrics = [("Среднее текущих оценок", current), ("Итоговая из Platonus", final)]
    rows = []
    scores = []
    for label, score in metrics:
        if score is None:
            rows.append(f"<tr><td>{label}</td><td>—</td><td>—</td><td>—</td></tr>")
            continue
        scores.append(score)
        letter, gpa = score_grade(score)
        rows.append(f"<tr><td>{label}</td><td>{score_text(score)}</td><td>{letter}</td><td>{gpa}</td></tr>")

    html = f"<h2>{h(subject)}</h2><p>{h(student)}</p>"
    args = {}
    if scores:
        file = InputFile(_chart(scores), filename="grades.png", attach=True)
        html += '<img src="tg://photo?id=grade-chart" alt="Оценки по шкале от 0 до 100"/>'
        args["chart"] = file
    html += (
        '<table bordered compact><tr><th>Показатель</th><th>Из 100</th><th>Буква</th><th>Из 4</th></tr>'
        + "".join(rows) + "</table>"
    )
    if current is not None:
        html += f"<p>Текущий балл — среднее по числовым оценкам из журнала ({len(marks)}).</p>"
    html += "<details><summary>РК, экзамен и история оценок</summary>"
    for block in history.split("\n\n"):
        html += "<p>" + block.replace("\n", "<br>") + "</p>"
    html += "</details>"
    args["rich_message"] = {"html": html, "skip_entity_detection": True}
    if scores:
        args["rich_message"]["media"] = [
            {"id": "grade-chart", "media": {"type": "photo", "media": args["chart"].attach_uri}},
        ]
    return args
