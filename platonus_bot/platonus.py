from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from html import unescape
import json
import re
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Iterable, Iterator, Mapping, Sequence

import httpx

from .journal_columns import ADDITIONAL_MARK_LABEL
from .models import DaySchedule, Exam, GradeEntry, Lesson, WeekSchedule


class PlatonusError(RuntimeError):
    """A safe-to-display Platonus integration error."""


class PlatonusAuthenticationError(PlatonusError):
    pass


class PlatonusAPIError(PlatonusError):
    pass


def _pick(mapping: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None and value != "":
            return value
    return default


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, Mapping):
        result = _pick(
            value,
            "name",
            "label",
            "fullName",
            "localizedFullName",
            "buildingName",
            "auditoryName",
            default="",
        )
        return _as_text(result)
    return ""


def _unwrap(payload: Any) -> Any:
    current = payload
    for _ in range(2):
        if not isinstance(current, Mapping):
            break
        for key in ("data", "result"):
            nested = current.get(key)
            if isinstance(nested, (Mapping, list)) and len(current) <= 4:
                current = nested
                break
        else:
            break
    return current


def _parse_date(value: Any) -> date | None:
    text = _as_text(value)
    if not text:
        return None
    text = text.split("T", 1)[0].split(" ", 1)[0]
    for pattern in ("%Y-%m-%d", "%d.%m.%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


def _nested(mapping: Mapping[str, Any], *path: str) -> Any:
    value: Any = mapping
    for key in path:
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    return value


def _iter_lesson_rows(day_data: Any) -> Iterator[tuple[int, Mapping[str, Any]]]:
    if isinstance(day_data, Mapping):
        container = day_data.get("lessons", day_data)
    else:
        container = day_data

    if isinstance(container, Mapping):
        parts: Iterable[tuple[Any, Any]] = container.items()
    elif isinstance(container, Sequence) and not isinstance(container, (str, bytes)):
        parts = enumerate(container, start=1)
    else:
        return

    for pair_key, block in parts:
        default_number = _as_int(pair_key)
        if isinstance(block, Mapping) and "lessons" in block:
            rows = block.get("lessons")
            default_number = _as_int(block.get("number"), default_number)
        else:
            rows = block

        if isinstance(rows, Mapping):
            if any(
                key in rows
                for key in ("lessonID", "subjectName", "studyGroupName", "studyGroupID")
            ):
                rows = [rows]
            else:
                rows = list(rows.values())
        if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
            continue

        for row in rows:
            if isinstance(row, Mapping):
                yield default_number, row


def _find_day(days: Any, weekday: int) -> Any:
    if isinstance(days, Mapping):
        return days.get(str(weekday), days.get(weekday, {}))
    if isinstance(days, Sequence) and not isinstance(days, (str, bytes)):
        for item in days:
            if not isinstance(item, Mapping):
                continue
            index = _as_int(_pick(item, "index", "weekDay", "day", "number"))
            if index == weekday:
                return item
    return {}


def _lesson_hours_map(payload: Mapping[str, Any]) -> dict[int, tuple[str, str]]:
    hours = _pick(payload, "lessonHours", "lessonHourList", default=[])
    result: dict[int, tuple[str, str]] = {}
    if not isinstance(hours, Sequence) or isinstance(hours, (str, bytes)):
        return result
    for item in hours:
        if not isinstance(item, Mapping):
            continue
        number = _as_int(_pick(item, "number", "displayNumber"))
        start = _as_text(_pick(item, "start", "startTime"))
        finish = _as_text(_pick(item, "finish", "end", "finishTime", "endTime"))
        if number:
            result[number] = (start[:5], finish[:5])
    return result


def _localized_subject(row: Mapping[str, Any]) -> str:
    subject = _as_text(_pick(row, "subjectName", "disciplineName"))
    if subject:
        return subject
    nested_subject = _nested(row, "studyGroup", "subject")
    if isinstance(nested_subject, Mapping):
        subject = _as_text(
            _pick(
                nested_subject,
                "subjectName",
                "subjectNameRU",
                "name",
                default="",
            )
        )
    return subject or _as_text(
        _pick(row, "studyGroupName", "groupname", default="Предмет")
    )


def _parse_lesson(
    row: Mapping[str, Any],
    default_number: int,
    hours: Mapping[int, tuple[str, str]],
) -> Lesson | None:
    if bool(row.get("empty")) or bool(row.get("expelledOrRetire")):
        return None

    number = _as_int(_pick(row, "number", "lessonNumber"), default_number)
    sub_number = _as_int(_pick(row, "subNumber", "lessonSubNumber"))
    hour_start, hour_finish = hours.get(number, ("", ""))
    start = _as_text(_pick(row, "start", "startTime", "startDate", default=hour_start))
    finish = _as_text(
        _pick(row, "finish", "end", "endTime", "finishTime", "endDate", default=hour_finish)
    )

    tutor = _as_text(_pick(row, "tutorName", "tutorShortName"))
    if not tutor:
        tutor = _as_text(_nested(row, "tutor", "localizedFullName")) or _as_text(
            _nested(row, "tutor", "fullName")
        )

    building = _as_text(_pick(row, "building", "buildingName"))
    auditory = _as_text(_pick(row, "auditory", "auditoryName"))
    lesson_type = _as_text(
        _pick(
            row,
            "groupTypeShortName",
            "studygroupShortName",
            "groupTypeFullName",
            "lessonTypeName",
        )
    )
    online = bool(_pick(row, "onlineClass", "isOnline", default=False))
    link = _as_text(_pick(row, "webinarLink", "link", "onlineClassLink"))

    return Lesson(
        number=number,
        sub_number=sub_number,
        start=start[:5],
        finish=finish[:5],
        subject=_localized_subject(row),
        lesson_type=lesson_type,
        tutor=tutor,
        building=building,
        auditory=auditory,
        online=online,
        webinar_link=link,
    )


def parse_week_schedule(
    payload: Any,
    week_number: int,
    monday: date,
    fallback_payload: Any | None = None,
) -> WeekSchedule:
    data = _unwrap(payload)
    fallback = _unwrap(fallback_payload) if fallback_payload is not None else {}
    if not isinstance(data, Mapping):
        data = {}
    if not isinstance(fallback, Mapping):
        fallback = {}

    timetable = _pick(data, "timetable", "studentTimetable", default={})
    if not isinstance(timetable, Mapping):
        timetable = {}
    days = _pick(timetable, "days", "weekDays", default={})
    hours = _lesson_hours_map(data) or _lesson_hours_map(fallback)

    parsed_days: dict[int, tuple[Lesson, ...]] = {}
    for weekday in range(1, 8):
        lessons: list[Lesson] = []
        seen: set[tuple[Any, ...]] = set()
        for default_number, row in _iter_lesson_rows(_find_day(days, weekday)):
            lesson = _parse_lesson(row, default_number, hours)
            if lesson is None:
                continue
            identity = (
                _pick(row, "lessonID", "webinarID", default=""),
                lesson.number,
                lesson.sub_number,
                lesson.subject,
                lesson.tutor,
                lesson.auditory,
            )
            if identity in seen:
                continue
            seen.add(identity)
            lessons.append(lesson)
        lessons.sort(key=lambda item: (item.number, item.sub_number, item.start, item.subject))
        parsed_days[weekday] = tuple(lessons)

    return WeekSchedule(monday=monday, week_number=week_number, days=parsed_days)


_GRADE_EXACT_KEYS = {
    "mark",
    "markvalue",
    "grade",
    "gradevalue",
    "score",
    "point",
    "points",
    "ball",
    "balls",
    "result",
    "average",
    "averagemark",
    "avgmark",
    "currentmark",
    "currentprogress",
    "rating",
    "admissionrating",
    "firstrating",
    "secondrating",
    "attestation",
    "attestation1",
    "attestation2",
    "att1",
    "att2",
    "midterm1",
    "midterm2",
    "rk1",
    "rk2",
    "exam",
    "exammark",
    "final",
    "finalmark",
    "finalgrade",
    "total",
    "totalmark",
    "coursework",
    "percent",
    "percentage",
}

_GRADE_LABELS = {
    "value": "Оценка",
    "mark": "Оценка",
    "markvalue": "Оценка",
    "grade": "Оценка",
    "gradevalue": "Оценка",
    "score": "Баллы",
    "point": "Баллы",
    "points": "Баллы",
    "ball": "Баллы",
    "balls": "Баллы",
    "result": "Результат",
    "average": "Средняя",
    "averagemark": "Средняя текущая",
    "avgmark": "Средняя текущая",
    "currentmark": "Текущая",
    "currentprogress": "Текущая успеваемость",
    "rating": "Рейтинг",
    "admissionrating": "Рейтинг допуска",
    "firstrating": "РК 1",
    "secondrating": "РК 2",
    "attestation": "Аттестация",
    "attestation1": "РК 1",
    "attestation2": "РК 2",
    "att1": "РК 1",
    "att2": "РК 2",
    "midterm1": "РК 1",
    "midterm2": "РК 2",
    "rk1": "РК 1",
    "rk2": "РК 2",
    "exam": "Экзамен",
    "exammark": "Экзамен",
    "final": "Итоговая",
    "finalmark": "Итоговая",
    "finalgrade": "Итоговая",
    "total": "Итого",
    "totalmark": "Итого",
    "coursework": "Курсовая",
    "percent": "Процент",
    "percentage": "Процент",
}


def _normal_key(key: str) -> str:
    return re.sub(r"[^a-zA-Z0-9а-яА-Я]", "", key).lower()


def _is_grade_key(
    key: str,
    value: Any,
    siblings: Mapping[str, Any] | None = None,
) -> bool:
    normalized = _normal_key(key)
    if normalized.endswith("id") or any(
        blocked in normalized
        for blocked in ("maximum", "maxmark", "count", "date", "status", "type", "name")
    ):
        return False
    if normalized in _GRADE_EXACT_KEYS:
        return True
    if normalized == "value" and siblings:
        sibling_keys = {_normal_key(str(item)) for item in siblings}
        return any(
            hint in sibling_keys
            for hint in (
                "recordid",
                "markid",
                "marktypename",
                "controltypename",
                "worktypename",
                "lessontypename",
            )
        )
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return False
    return any(
        normalized.endswith(suffix)
        for suffix in ("mark", "grade", "score", "rating", "result")
    )


def _grade_value(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (int, float)):
        return str(value)
    text = unescape(str(value)).strip()
    if text.lower() in {"", "null", "none", "undefined", "-"}:
        return ""
    return text


def _subject_context(node: Mapping[str, Any], inherited: tuple[str, str]) -> tuple[str, str]:
    inherited_name, inherited_id = inherited
    subject_id = _as_text(
        _pick(
            node,
            "subjectID",
            "subjectId",
            "disciplineID",
            "disciplineId",
            "studyGroupID",
            "studygroupid",
            default=inherited_id,
        )
    )
    subject_name = _as_text(
        _pick(
            node,
            "subjectName",
            "disciplineName",
            "studyGroupName",
            "discipline",
            "subject",
            default=inherited_name,
        )
    )
    nested_subject = node.get("subject")
    if isinstance(nested_subject, Mapping):
        subject_name = _as_text(
            _pick(nested_subject, "subjectName", "name", default=subject_name)
        )
        subject_id = _as_text(
            _pick(nested_subject, "subjectID", "ID", "id", default=subject_id)
        )
    if not subject_name and subject_id:
        subject_name = _as_text(node.get("name"))
    return subject_name or inherited_name, subject_id or inherited_id


def _record_descriptor(node: Mapping[str, Any], path: tuple[str, ...]) -> tuple[str, str, str]:
    record_id = _as_text(
        _pick(node, "recordID", "recordId", "markID", "markId", "lessonID", default="")
    )
    record_date = _as_text(
        _pick(node, "publicationDate", "markDate", "date", "lessonDate", "controlDate", default="")
    )
    record_type = _as_text(
        _pick(
            node,
            "controlTypeName",
            "lessonTypeName",
            "workTypeName",
            "markTypeName",
            "typeName",
            "title",
            default="",
        )
    )
    identity = "|".join(part for part in (record_id, record_date, record_type) if part)
    if not identity:
        identity = "/".join(path[-3:]) or "summary"
    label = " · ".join(part for part in (record_date, record_type) if part)
    return identity, label, record_date


def extract_grade_entries(
    payload: Any,
    year: Any,
    term: Any,
    default_subject: str = "",
    default_subject_id: str = "",
) -> list[GradeEntry]:
    """Extract stable grade values from known and future-compatible journal JSON."""

    entries: dict[str, GradeEntry] = {}
    period = f"{year}:{term}"

    def walk(
        node: Any,
        path: tuple[str, ...],
        inherited_subject: tuple[str, str],
    ) -> None:
        if isinstance(node, Mapping):
            subject_name, subject_id = _subject_context(node, inherited_subject)
            identity, record_label, record_date = _record_descriptor(node, path)
            for key, value in node.items():
                if isinstance(value, (Mapping, list, tuple)):
                    continue
                rendered = _grade_value(value)
                if not rendered or not _is_grade_key(str(key), value, node):
                    continue
                normalized = _normal_key(str(key))
                friendly = _GRADE_LABELS.get(normalized, str(key))
                if normalized == "mark" and path[-2:-1] == ("exams",):
                    mark_name = _as_text(node.get("name"))
                    friendly = {
                        "рк1": "РК 1", "рк2": "РК 2", "экз": "Экзамен",
                        "экзамен": "Экзамен",
                    }.get(_normal_key(mark_name), mark_name or friendly)
                label = f"{record_label}: {friendly}" if record_label else friendly
                subject = subject_name or default_subject or "Предмет"
                subject_key = subject_id or default_subject_id or subject.casefold()
                raw_key = f"{period}|{subject_key}|{identity}|{normalized}"
                stable_key = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()
                entries[stable_key] = GradeEntry(
                    key=stable_key,
                    subject=subject,
                    label=label,
                    value=rendered,
                    record_date=record_date,
                )
            for key, value in node.items():
                if isinstance(value, (Mapping, list, tuple)):
                    walk(value, path + (str(key),), (subject_name, subject_id))
        elif isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
            for index, value in enumerate(node):
                walk(value, path + (str(index),), inherited_subject)

    walk(_unwrap(payload), (), (default_subject, default_subject_id))
    return sorted(entries.values(), key=lambda item: (item.subject.casefold(), item.label, item.key))


def find_subjects(payload: Any) -> list[tuple[str, str]]:
    subjects: dict[str, str] = {}

    def walk(node: Any, inherited: tuple[str, str] = ("", "")) -> None:
        if isinstance(node, Mapping):
            name, subject_id = _subject_context(node, inherited)
            if name and subject_id:
                subjects.setdefault(subject_id, name)
            for value in node.values():
                if isinstance(value, (Mapping, list, tuple)):
                    walk(value, (name, subject_id))
        elif isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
            for value in node:
                walk(value, inherited)

    walk(_unwrap(payload))
    return sorted(subjects.items(), key=lambda item: item[1].casefold())


def extract_dated_marks(
    payload: Any, subject: str, identity: str, *, require_complete: bool = False
) -> list[GradeEntry]:
    groups = _unwrap(payload)
    if not isinstance(groups, list):
        return []
    def malformed():
        if require_complete:
            raise PlatonusAPIError("Platonus вернул неполную структуру журнала")

    entries = []
    for group in groups:
        if not isinstance(group, Mapping) or not isinstance(group.get("Marks"), Mapping):
            malformed()
            continue
        description = _as_text(group.get("Name"))
        tutor = _as_text(group.get("TutorFullName"))
        if tutor:
            description = f"{description} ({tutor})" if description else tutor
        for month in group["Marks"].values():
            if not isinstance(month, Mapping) or not isinstance(month.get("Marks"), Mapping):
                malformed()
                continue
            for cells in month["Marks"].values():
                if not isinstance(cells, list):
                    malformed()
                    continue
                for index, cell in enumerate(cells):
                    if not isinstance(cell, Mapping):
                        malformed()
                        continue
                    kind = _as_int(cell.get("MarkType"), 0)
                    if kind not in (1, 2, 17) and kind < 100:
                        continue
                    stamp = cell.get("MarkDate")
                    if not isinstance(stamp, Mapping):
                        malformed()
                        continue
                    try:
                        day = date(int(stamp["Year"]), int(stamp["Month"]), int(stamp["Day"]))
                    except (KeyError, ValueError, TypeError):
                        malformed()
                        continue
                    value = cell.get("Mark")
                    if kind >= 100 or value == -1 or cell.get("AddMarkTypeID"):
                        value = cell.get("MarkName") or value
                    value = "т" if value == -3 else _grade_value(value)
                    if not value:
                        continue
                    label = f"{day:%d.%m.%Y} · {description}" if description else f"{day:%d.%m.%Y}"
                    if kind == 2:
                        label += f" · {ADDITIONAL_MARK_LABEL}"
                    key = f"{identity}|{group.get('Id')}|{day}|{kind}|{cell.get('Ordinal')}|{index}"
                    entries.append(GradeEntry(
                        key=hashlib.sha1(key.encode()).hexdigest(),
                        subject=subject, label=label, value=value, record_date=day.isoformat(),
                        rating_number=_as_int(cell.get("RatingNumber"), 0) or None,
                        lesson_group=description,
                    ))
    return entries


@dataclass(slots=True)
class _RequestPause:
    until: float = 0.0


class PlatonusClient:
    def __init__(
        self,
        base_url: str,
        login: str,
        password: str,
        *,
        language_code: str = "ru",
        language_id: int = 1,
        timeout_seconds: float = 30,
        verify_tls: bool = True,
        timezone: Any = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.login_name = login
        self.password = password
        self.language_code = language_code
        self.language_id = language_id
        self.timezone = timezone
        self._token = ""
        self._sid = ""
        self.grade_history_complete = True
        self.last_exam_period: tuple[str, str] | None = None
        self.last_academic_period: tuple[str, str] | None = None
        self._login_lock = asyncio.Lock()
        self._request_pause = _RequestPause()
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_seconds),
            verify=verify_tls,
            follow_redirects=True,
            trust_env=False,
            transport=transport,
            headers={
                "Accept": "application/json, text/plain, */*",
                "User-Agent": "PlatonusKSTU-TelegramBot/1.0",
            },
        )

    async def close(self) -> None:
        await self._client.aclose()

    def share_request_pause(self, other: PlatonusClient) -> None:
        self._request_pause = other._request_pause

    def _check_request_pause(self) -> None:
        if asyncio.get_running_loop().time() < self._request_pause.until:
            raise PlatonusAPIError("Platonus ограничил запросы. Проверка временно отложена.")

    def _check_rate_limit(self, response: httpx.Response) -> None:
        if response.status_code != 429:
            return
        retry_after = response.headers.get("Retry-After", "")
        try:
            if retry_after.isdecimal():
                delay = int(retry_after)
            else:
                delay = (parsedate_to_datetime(retry_after).astimezone(timezone.utc) -
                         datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            delay = 1800
        self._request_pause.until = max(
            self._request_pause.until, asyncio.get_running_loop().time() + max(60, delay),
        )
        self._check_request_pause()

    async def login(self, *, force: bool = False) -> None:
        async with self._login_lock:
            self._check_request_pause()
            if self._token and not force:
                return
            try:
                response = await self._client.post(
                    "/rest/api/login",
                    json={
                        "login": self.login_name,
                        "iin": None,
                        "icNumber": None,
                        "password": self.password,
                        "authForDeductedStudentsAndGraduates": False,
                    },
                    headers={"language": str(self.language_id)},
                )
            except httpx.HTTPError as exc:
                raise PlatonusAuthenticationError(
                    "Platonus недоступен: ошибка соединения при входе"
                ) from exc

            self._check_rate_limit(response)
            if response.status_code >= 400:
                raise PlatonusAuthenticationError(
                    f"Platonus отклонил вход (HTTP {response.status_code})"
                )
            try:
                data = response.json()
            except ValueError as exc:
                raise PlatonusAuthenticationError(
                    "Platonus вернул неожиданный ответ при входе"
                ) from exc
            if not isinstance(data, Mapping):
                raise PlatonusAuthenticationError("Некорректный ответ авторизации Platonus")

            status = _as_text(data.get("login_status")).casefold()
            token = _as_text(_pick(data, "auth_token", "access_token", "token"))
            sid = _as_text(data.get("sid"))
            if "verification" in status or _pick(data, "challengeId", "challengeID"):
                raise PlatonusAuthenticationError(
                    "Platonus запросил код подтверждения. Автономный вход с 2FA не поддерживается."
                )
            if not token or (status and status not in {"success", "ok", "true", "1"}):
                raise PlatonusAuthenticationError(
                    "Не удалось войти в Platonus: проверьте логин и пароль"
                )
            self._token = token
            self._sid = sid

    def _auth_headers(self) -> dict[str, str]:
        headers = {"token": self._token, "language": str(self.language_id)}
        if self._sid:
            headers["sid"] = self._sid
        return headers

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        retry_auth: bool = True,
        **kwargs: Any,
    ) -> Any:
        await self.login()
        self._check_request_pause()
        headers = dict(kwargs.pop("headers", {}))
        headers.update(self._auth_headers())
        try:
            response = await self._client.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise PlatonusAPIError(f"Ошибка соединения с Platonus для {path}") from exc

        self._check_rate_limit(response)
        if response.status_code == 401 and retry_auth:
            self._token = ""
            self._sid = ""
            await self.login(force=True)
            return await self._request_json(
                method, path, retry_auth=False, headers=kwargs.pop("headers", {}), **kwargs
            )
        if response.status_code >= 400:
            raise PlatonusAPIError(
                f"Platonus вернул HTTP {response.status_code} для {path}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise PlatonusAPIError(f"Platonus вернул не-JSON ответ для {path}") from exc

    @staticmethod
    def _schedule_filter() -> dict[str, Any]:
        return {
            "studentTypeID": 1,
            "statusID": 1,
            "disciplineStudyLanguageIds": [1, 2, 3],
            "week": 1,
        }

    async def schedule_initial(self) -> Mapping[str, Any]:
        data = _unwrap(
            await self._request_json(
                "POST",
                f"/rest/schedule/userSchedule/student/initial/0/{self.language_code}",
                json=self._schedule_filter(),
            )
        )
        if not isinstance(data, Mapping):
            raise PlatonusAPIError("Platonus вернул некорректные параметры расписания")
        return data

    def _week_for_date(self, initial: Mapping[str, Any], target: date, today: date) -> int:
        target_monday = target - timedelta(days=target.isoweekday() - 1)
        current_monday = today - timedelta(days=today.isoweekday() - 1)
        raw_selected_week = _pick(initial, "selectedWeek", "week")
        if raw_selected_week is not None:
            selected_week = _as_int(raw_selected_week, 1)
            return selected_week + ((target_monday - current_monday).days // 7)

        semester_start = _parse_date(
            _pick(initial, "startSemesterPeriod", "semesterStartDate", "startDate")
        )
        if semester_start and target >= semester_start:
            semester_monday = semester_start - timedelta(
                days=semester_start.isoweekday() - 1
            )
            return ((target_monday - semester_monday).days // 7) + 1
        return 1 + ((target_monday - current_monday).days // 7)

    async def get_week_schedule(
        self,
        target: date,
        *,
        today: date | None = None,
        initial: Mapping[str, Any] | None = None,
        week_number: int | None = None,
    ) -> WeekSchedule:
        if today is None:
            today = datetime.now(self.timezone).date() if self.timezone else date.today()
        if initial is None:
            initial = await self.schedule_initial()
        if week_number is None:
            week_number = self._week_for_date(initial, target, today)
        if week_number < 1:
            raise PlatonusAPIError("Запрошенная дата находится до начала семестра")

        params = self._schedule_filter()
        returned_params = initial.get("params")
        if isinstance(returned_params, Mapping):
            params.update(returned_params)
        study_year = _pick(initial, "selectedStudyYear", "studyYear")
        term = _pick(initial, "selectedTerm", "term")
        if study_year is not None:
            params["studyYear"] = study_year
        if term is not None:
            params["term"] = term
        params["week"] = week_number

        calculated = await self._request_json(
            "POST",
            f"/rest/schedule/userSchedule/student/calculate/0/{self.language_code}",
            json=params,
        )
        monday = target - timedelta(days=target.isoweekday() - 1)
        payload = _unwrap(calculated)
        if not isinstance(payload, Mapping) or not isinstance(
            _pick(payload, "timetable", "studentTimetable"), Mapping
        ):
            raise PlatonusAPIError("Platonus не вернул данные расписания")
        return parse_week_schedule(calculated, week_number, monday, initial)

    async def get_day_schedule(
        self,
        target: date,
        *,
        today: date | None = None,
    ) -> DaySchedule:
        week = await self.get_week_schedule(target, today=today)
        return DaySchedule(
            day=target,
            week_number=week.week_number,
            lessons=week.days.get(target.isoweekday(), ()),
        )

    async def get_exams(self) -> list[Exam]:
        path = "/rest/schedule/userSchedule/student/exam"
        payload = _unwrap(await self._request_json(
            "GET", f"{path}/initial/0/{self.language_code}"
        ))
        if not isinstance(payload, Mapping) or not isinstance(payload.get("examSchedules"), list):
            raise PlatonusAPIError("Platonus не вернул расписание экзаменов")

        year, term = payload.get("selectedYear"), payload.get("selectedTerm")
        if year is not None and term is not None:
            self.last_exam_period = (str(year), str(term))
        exams: dict[tuple[str, str, str, str], Exam] = {}
        rows = list(payload["examSchedules"])
        if payload.get("stateExam"):
            year, term = payload.get("selectedYear"), payload.get("selectedTerm")
            if year is not None and term is not None:
                state = _unwrap(await self._request_json(
                    "GET", f"{path}/calculate/0/1/{year}/{term}/{self.language_code}"
                ))
                if not isinstance(state, Mapping) or not isinstance(state.get("examSchedules"), list):
                    raise PlatonusAPIError("Platonus не вернул расписание итоговой аттестации")
                rows.extend(state["examSchedules"])

        for row in rows:
            if not isinstance(row, Mapping):
                continue
            exam_date = row.get("examDate")
            day = None
            if isinstance(exam_date, Mapping):
                try:
                    day = date(int(exam_date["year"]), int(exam_date["month"]), int(exam_date["day"]))
                except (KeyError, TypeError, ValueError):
                    day = _parse_date(_pick(exam_date, "date2", "dateDayMonthYear"))
            if day is None:
                day = _parse_date(_pick(row, "displayDate", "day"))
            if day is None:
                raise PlatonusAPIError("Platonus вернул экзамен без корректной даты")
            exam = Exam(
                subject=_as_text(_pick(row, "subjectName", default="Экзамен")),
                date=day.isoformat() if day else "",
                time=_as_text(row.get("examTime")),
                auditory=" · ".join(
                    _as_text(row[key]) for key in ("buildingName", "auditoryName") if row.get(key)
                ),
                exam_type=_as_text(row.get("examType")) or "Экзамен",
                exam_id=_as_text(row.get("examTimetableID")),
            )
            exams[(exam.exam_id or exam.subject, exam.date, exam.time, exam.exam_type)] = exam
        return sorted(exams.values(), key=lambda exam: (
            _parse_date(exam.date) or date.max, exam.time, exam.subject.casefold()
        ))

    @staticmethod
    def _selected_from_list(payload: Any, *value_keys: str) -> Any:
        data = _unwrap(payload)
        if isinstance(data, Mapping):
            selected = _pick(
                data,
                "selected",
                "selectedValue",
                "selectedStudyYear",
                "selectedTerm",
                "current",
            )
            if selected is not None and not isinstance(selected, (Mapping, list)):
                return selected
            rows = _pick(data, "list", "items", "studyYears", "terms", default=[])
        else:
            rows = data
        if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
            return None
        candidates = [row for row in rows if isinstance(row, Mapping)]
        chosen = next(
            (
                row
                for row in candidates
                if bool(_pick(row, "selected", "current", "isCurrent", default=False))
            ),
            candidates[0] if candidates else None,
        )
        if chosen is None:
            return rows[0] if rows else None
        return _pick(chosen, *value_keys, "value", "ID", "id")

    async def current_academic_period(self) -> tuple[Any, Any]:
        try:
            initial = await self.schedule_initial()
            year = _pick(initial, "selectedStudyYear", "studyYear")
            term = _pick(initial, "selectedTerm", "term")
            if year is not None and term is not None:
                return year, term
        except PlatonusError:
            pass

        years_payload, terms_payload = await asyncio.gather(
            self._request_json(
                "GET", f"/rest/mobile/student/studyYears/{self.language_code}"
            ),
            self._request_json("GET", f"/rest/mobile/tutor/terms/{self.language_code}"),
        )
        year = self._selected_from_list(years_payload, "studyYear", "year")
        term = self._selected_from_list(terms_payload, "term", "number")
        if year is None or term is None:
            raise PlatonusAPIError("Не удалось определить текущий учебный год и семестр")
        return year, term

    async def get_grades(self) -> list[GradeEntry]:
        self.grade_history_complete = True
        year, term = await self.current_academic_period()
        self.last_academic_period = (str(year), str(term))
        journal = await self._request_json(
            "GET", f"/rest/api/journal/{year}/{term}/{self.language_code}"
        )
        entries = extract_grade_entries(journal, year, term)
        subjects = _unwrap(journal)
        if not isinstance(subjects, list):
            raise PlatonusAPIError("Platonus вернул некорректный журнал")
        if subjects:
            try:
                viewer = await self.schedule_initial()
                student_id = _as_text(viewer.get("studentID"))
            except PlatonusError:
                student_id = ""
            if not student_id.isdecimal():
                self.grade_history_complete = False

            async def load_records(row: Mapping[str, Any]) -> list[GradeEntry]:
                subject_id = _as_text(row.get("subjectID"))
                query_id = _as_text(row.get("queryId"))
                subject = _as_text(row.get("subjectName"))
                if not all((subject_id.isdecimal(), student_id.isdecimal(), query_id, subject)):
                    self.grade_history_complete = False
                    return []
                try:
                    records = await self._request_json(
                        "GET", f"/subject/{year}/{term}/{subject_id}/{student_id}",
                        params={"queryID": query_id},
                    )
                except PlatonusError:
                    self.grade_history_complete = False
                    return []
                if not isinstance(_unwrap(records), list):
                    self.grade_history_complete = False
                    return []
                try:
                    return extract_dated_marks(
                        records, subject, f"{year}:{term}:{subject_id}:{query_id}", require_complete=True,
                    )
                except PlatonusError:
                    self.grade_history_complete = False
                    return []

            if any(not isinstance(row, Mapping) for row in subjects):
                self.grade_history_complete = False
            if student_id.isdecimal():
                for row in subjects:
                    if isinstance(row, Mapping):
                        entries.extend(await load_records(row))
                    if not self.grade_history_complete:
                        break

        from dataclasses import replace
        tutors = {row.get("subjectName"): _as_text(row.get("tutorList"))
                  for row in subjects if isinstance(row, Mapping)}
        unique = {entry.key: replace(entry, tutors=tutors.get(entry.subject, "")) for entry in entries}
        return sorted(
            unique.values(), key=lambda item: (item.subject.casefold(), item.label, item.key)
        )

    async def healthcheck(self) -> None:
        await self.login(force=True)
        await self.schedule_initial()
