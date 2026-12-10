"""Rich Messages for subject cards and the semester overview."""

from colorsys import hsv_to_rgb
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from io import BytesIO
import re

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


_COURSE_CODE = r"[^\W\d_]{2,14}(?:-\d[A-Za-z0-9]*(?:-[A-Za-z0-9]+)*|\s+\d{3,8}(?:-+[A-Za-z0-9]+)+)"


def subject_title(subject):
    title = subject.strip()
    suffix = re.search(rf"(?:\s*\({_COURSE_CODE}\)|\s+{_COURSE_CODE})$", title)
    if suffix:
        return title[:suffix.start()].rstrip(" -–—") or title
    return title


def _score_color(score):
    return tuple(round(c * 255) for c in hsv_to_rgb(float(score) / 100 * 0.35, 0.58, 0.93))


def _chart(scores):
    width, height = 720, 350
    image = Image.new("RGB", (width * 2, height * 2), "#101218")
    draw = ImageDraw.Draw(image)
    number_font = ImageFont.load_default(size=104)
    grade_font = ImageFont.load_default(size=53)
    scale_font = ImageFont.load_default(size=31)
    tile_width, gap = 305, 28
    left = (width - tile_width * len(scores) - gap * (len(scores) - 1)) // 2
    for index, score in enumerate(scores):
        tile_left = (left + index * (tile_width + gap)) * 2
        x, y = tile_left + tile_width, height - 14
        tile = (tile_left, 30, tile_left + tile_width * 2, (height - 15) * 2)
        draw.rounded_rectangle(tile, radius=42, fill="#1b1f29")
        radius, ring_width = 219, 27
        box = (x - radius, y - radius, x + radius, y + radius)
        color = _score_color(score)
        draw.arc(box, 0, 360, fill="#394151", width=ring_width)
        if score:
            draw.arc(box, -90, -90 + float(score) * 3.6, fill=color, width=ring_width)
        letter, _ = score_grade(score)
        draw.text((x, y - 32), score_text(score), font=number_font, anchor="mm", fill="#f8fafc")
        draw.text((x, y + 65), letter.replace("−", "-"), font=grade_font, anchor="mm", fill=color)
        draw.text((x, tile[3] - 35), "/ 100", font=scale_font, anchor="mm", fill="#a7b1c1")
    buffer = BytesIO()
    image.resize((width, height), Image.Resampling.LANCZOS).save(buffer, format="PNG")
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

    html = ""
    args = {}
    if scores:
        file = InputFile(_chart(scores), filename="grades.png", attach=True)
        html += '<img src="tg://photo?id=grade-chart" alt="Оценки по шкале от 0 до 100"/>'
        args["chart"] = file
    html += f"<h2>{h(subject_title(subject))}</h2><p>{h(student)}</p>"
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



def build_grade_overview(student, subjects, *, history_complete=True):
    """Render semester results without treating missing marks as zeros."""
    rows = []
    rk_averages = []
    finals = []

    def mark(value):
        return "—" if value is None else score_text(value)

    for subject, values in subjects:
        rk1 = score_value(values.get("РК 1"))
        rk2 = score_value(values.get("РК 2"))
        exam = score_value(values.get("Экзамен"))
        final = score_value(values.get("Итоговая"))
        average = None
        if rk1 is not None and rk2 is not None:
            average = (rk1 + rk2) / 2
            rk_averages.append(average)
        if final is not None:
            finals.append(final)
        elif exam == 0:
            # Platonus uses zero as the exam placeholder before the result is published.
            exam = None
        final_label = "—" if final is None else f"<b>{mark(final)} {score_grade(final)[0]}</b>"
        rows.append(
            f"<tr><td>{h(subject_title(subject))}</td><td>{mark(rk1)} / {mark(rk2)}</td>"
            f"<td>{mark(average)}</td><td>{mark(exam)} / {final_label}</td></tr>"
        )

    count = len(rows)
    html = f"<h2>Оценки за семестр</h2><p>{h(student)}</p>"
    if not count:
        return {"html": html + "<p>В журнале пока нет оценок.</p>", "skip_entity_detection": True}

    indicators = [f"<b>Итоги выставлены</b> · {len(finals)} из {count}"]
    if rk_averages:
        overall = sum(rk_averages) / len(rk_averages)
        indicators.append(f"<b>Средний балл РК</b> · {mark(overall)} из 100 · предметов: {len(rk_averages)} из {count}")
    if finals:
        indicators.append(f"<b>Средний итог</b> · {mark(sum(finals) / len(finals))} из 100")
    html += "<p>" + "<br>".join(indicators) + "</p>"
    html += (
        '<table bordered striped compact><tr><th>Предмет</th><th>РК1 / РК2</th>'
        '<th>Ср. РК</th><th>Экз. / итог</th></tr>' + "".join(rows) + "</table>"
    )
    if not history_complete:
        html += "<p>Часть истории недоступна. Открой /grades ещё раз позже.</p>"
    html += "<p>Выбери предмет, чтобы увидеть диаграммы и историю оценок.</p>"
    return {"html": html, "skip_entity_detection": True}
