"""Labels for teaching groups in the Platonus journal."""

import re

_GROUP_KIND = {
    "L": "Лекция",
    "P": "Практика / семинар",
    "PR": "Практика / семинар",
    "SEM": "Семинар",
    "LAB": "Лабораторная",
    "SRSP": "СРСП",
    "SRS": "СРС",
}


def lesson_group_kind(description: str) -> str | None:
    group = description.split(" · ", 1)[0].split(" (", 1)[0].strip()
    match = re.search(r"-([a-z]+)$", group, re.IGNORECASE)
    return _GROUP_KIND.get(match[1].upper()) if match else None


def dated_grade_caption(label: str) -> str:
    day, _, group = label.partition(" · ")
    kind = lesson_group_kind(group)
    return f"{day} · {kind} · {group}" if kind else label


def label_with_rating(label: str, rating: int | None) -> str:
    return f"{label} · РК{rating}" if rating in (1, 2) else label


ADDITIONAL_MARK_LABEL = "Отметка журнала"


def lesson_history_entry(entry):
    # MarkType 2 is already represented by the RK summary. Keep raw
    # snapshots intact so upgrading does not emit false removals.
    return bool(entry.record_date) and not (
        entry.rating_number in (1, 2)
        and entry.label.endswith(" · " + ADDITIONAL_MARK_LABEL)
    )
