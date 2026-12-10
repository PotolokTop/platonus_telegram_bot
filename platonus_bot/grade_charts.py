"""Rich Messages for subject cards and the semester overview."""

import asyncio
from colorsys import hsv_to_rgb
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from io import BytesIO
import logging
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from imageio_ffmpeg import get_ffmpeg_exe
from PIL import Image, ImageDraw, ImageFont
from telegram import InputFile
from telegram.error import BadRequest

from .formatters import h

LOGGER = logging.getLogger(__name__)
CHART_SIZE = (720, 302)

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


def _chart_frame(scores, progress):
    width, height = CHART_SIZE
    image = Image.new("RGB", (width * 2, height * 2), "#101218")
    draw = ImageDraw.Draw(image)
    fonts = [ImageFont.load_default(size=size) for size in (77, 40, 32)]
    number_font, grade_font, label_font = fonts
    tile_width, gap = 210, 18
    left = (width - 3 * tile_width - 2 * gap) // 2
    for index, (label, score) in enumerate(zip(("PK1", "PK2", "EXAM"), scores)):
        tile_left = (left + index * (tile_width + gap)) * 2
        x, y, radius = tile_left + tile_width, 278, 156
        tile = (tile_left, 26, tile_left + tile_width * 2, (height - 13) * 2)
        draw.rounded_rectangle(tile, radius=36, fill="#1b1f29")
        draw.text((x, 77), label, font=label_font, anchor="mm", fill="#c2cbd7")
        box = (x - radius, y - radius, x + radius, y + radius)
        draw.arc(box, 0, 360, fill="#394151", width=22)
        if score is None:
            draw.text((x, y), "–", font=number_font, anchor="mm", fill="#a7b1c1")
        else:
            color = _score_color(score)
            if score and progress:
                draw.arc(box, -90, -90 + float(score) * progress * 3.6, fill=color, width=22)
            shown = score_text(score) if progress == 1 else str(int(float(score) * progress))
            draw.text((x, y - 20), shown, font=number_font, anchor="mm", fill="#f8fafc")
            letter, _ = score_grade(score)
            draw.text((x, y + 57), letter.replace("−", "-"), font=grade_font, anchor="mm", fill=color)
        draw.text((x, 500), "/ 100", font=label_font, anchor="mm", fill="#a7b1c1")
    return image.resize((width, height), Image.Resampling.LANCZOS)


def _chart_file(scores):
    buffer = BytesIO()
    _chart_frame(scores, 1).save(buffer, format="PNG")
    return InputFile(buffer.getvalue(), filename="grades.png", attach=True)


def _chart_video(scores):
    width, height = CHART_SIZE
    fps = 30
    steps = 45
    with TemporaryDirectory(prefix="platonus-grade-") as directory:
        path = Path(directory) / "grades.mp4"
        command = [
            get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-nostdin",
            "-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{width}x{height}",
            "-framerate", str(fps), "-i", "pipe:0",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "fast",
            "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(path),
        ]
        with subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL) as encoder:
            for step in range(steps):
                progress = 1 - (1 - step / steps) ** 2
                encoder.stdin.write(_chart_frame(scores, progress).tobytes())
            final_frame = _chart_frame(scores, 1).tobytes()
            for _ in range(fps):
                encoder.stdin.write(final_frame)
            encoder.stdin.close()
            try:
                status = encoder.wait(timeout=10)
            except subprocess.TimeoutExpired:
                encoder.kill()
                raise
            if status != 0:
                raise RuntimeError("Не удалось закодировать видео оценок.")
        return InputFile(path.read_bytes(), filename="grades.mp4", attach=True)


def build_grade_card(student, subject, entries, values, history, *, animate=True):
    marks = [
        value for entry in entries
        if entry.record_date and (value := score_value(entry.value)) is not None
    ]
    current = sum(marks) / len(marks) if marks else None
    final = score_value(values.get("Итоговая"))
    rk1 = score_value(values.get("РК 1"))
    rk2 = score_value(values.get("РК 2"))
    exam = score_value(values.get("Экзамен"))
    if final is None and exam == 0:
        exam = None
    scores = (rk1, rk2, exam)
    metrics = [
        ("РК1", rk1), ("РК2", rk2), ("Экзамен", exam),
        ("Среднее текущих оценок", current), ("Итоговая из Platonus", final),
    ]
    rows = []
    for label, score in metrics:
        if score is None:
            rows.append(f"<tr><td>{label}</td><td>—</td><td>—</td><td>—</td></tr>")
            continue
        letter, gpa = score_grade(score)
        rows.append(f"<tr><td>{label}</td><td>{score_text(score)}</td><td>{letter}</td><td>{gpa}</td></tr>")

    args = {"chart": _chart_file(scores)}
    media = [{"id": "grade-chart", "media": {"type": "photo", "media": args["chart"].attach_uri}}]
    html = '<img src="tg://photo?id=grade-chart" alt="РК1, РК2 и экзамен по шкале от 0 до 100"/>'
    html += f"<h2>{h(subject_title(subject))}</h2><p>{h(student)}</p>"
    html += (
        '<table bordered compact><tr><th>Показатель</th><th>Из 100</th><th>Буква</th><th>Из 4</th></tr>'
        + "".join(rows) + "</table>"
    )
    if current is not None:
        html += f"<p>Текущий балл — среднее по числовым оценкам из журнала ({len(marks)}).</p>"
    if animate and any(scores):
        try:
            args["clip"] = _chart_video(scores)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            LOGGER.warning("Видео оценок недоступно: %s", type(exc).__name__)
        else:
            media.append({
                "id": "grade-clip",
                "media": {
                    "type": "video", "media": args["clip"].attach_uri, "supports_streaming": True,
                    "width": CHART_SIZE[0], "height": CHART_SIZE[1],
                },
            })
            html += '<details><summary>Посмотреть заполнение диаграмм</summary><video src="tg://video?id=grade-clip"></video></details>'
    html += "<details><summary>РК, экзамен и история оценок</summary>"
    for block in history.split("\n\n"):
        html += "<p>" + block.replace("\n", "<br>") + "</p>"
    html += "</details>"
    args["rich_message"] = {"html": html, "skip_entity_detection": True, "media": media}
    return args


async def send_grade_card(bot, chat_id, student, subject, entries, values, history):
    payload = await asyncio.to_thread(build_grade_card, student, subject, entries, values, history)
    try:
        return await bot.do_api_request("sendRichMessage", api_kwargs={"chat_id": chat_id, **payload})
    except BadRequest:
        if "clip" not in payload:
            raise
    payload = await asyncio.to_thread(
        build_grade_card, student, subject, entries, values, history, animate=False,
    )
    return await bot.do_api_request("sendRichMessage", api_kwargs={"chat_id": chat_id, **payload})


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
