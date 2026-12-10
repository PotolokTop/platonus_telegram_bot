from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv


PROJECT_DIR = Path(__file__).resolve().parent.parent


class ConfigError(ValueError):
    """Raised when required configuration is absent or invalid."""


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigError(f"Не задана переменная {name} в файле .env")
    return value


def _optional_int(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"Переменная {name} должна быть целым числом") from exc


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "да"}


@dataclass(frozen=True, slots=True)
class Config:
    platonus_base_url: str
    platonus_login: str
    platonus_password: str
    telegram_bot_token: str
    owner_chat_id: int | None
    bind_code: str | None
    timezone_name: str
    grade_check_minutes: int
    language_code: str
    language_id: int
    database_path: Path
    request_timeout_seconds: float
    verify_tls: bool
    rich_grade_cards: bool = False

    @property
    def timezone(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ConfigError(
                f"Не найден часовой пояс {self.timezone_name}. "
                "Установите зависимости из requirements.txt."
            ) from exc

    @classmethod
    def from_env(cls) -> "Config":
        load_dotenv(PROJECT_DIR / ".env")

        base_url = os.getenv(
            "PLATONUS_BASE_URL", "https://platonus.kstu.kz"
        ).strip().rstrip("/")
        if not base_url.startswith(("https://", "http://")):
            raise ConfigError("PLATONUS_BASE_URL должен начинаться с https://")

        grade_check_minutes = _optional_int("GRADE_CHECK_MINUTES") or 60
        if not 15 <= grade_check_minutes <= 1440:
            raise ConfigError("GRADE_CHECK_MINUTES должен быть от 15 до 1440")

        language_id = _optional_int("PLATONUS_LANGUAGE_ID") or 1
        timeout_raw = os.getenv("REQUEST_TIMEOUT_SECONDS", "30").strip()
        try:
            timeout = float(timeout_raw)
        except ValueError as exc:
            raise ConfigError("REQUEST_TIMEOUT_SECONDS должен быть числом") from exc
        if timeout < 5:
            raise ConfigError("REQUEST_TIMEOUT_SECONDS должен быть не меньше 5")

        database_raw = os.getenv("DATABASE_PATH", "data/bot.sqlite3").strip()
        database_path = Path(database_raw)
        if not database_path.is_absolute():
            database_path = PROJECT_DIR / database_path

        bind_code = os.getenv("BOT_BIND_CODE", "").strip() or None
        return cls(
            platonus_base_url=base_url,
            platonus_login=_required("PLATONUS_LOGIN"),
            platonus_password=_required("PLATONUS_PASSWORD"),
            telegram_bot_token=_required("TELEGRAM_BOT_TOKEN"),
            owner_chat_id=_optional_int("OWNER_CHAT_ID"),
            bind_code=bind_code,
            timezone_name=os.getenv("TIMEZONE", "Asia/Almaty").strip(),
            grade_check_minutes=grade_check_minutes,
            language_code=os.getenv("PLATONUS_LANGUAGE", "ru").strip(),
            language_id=language_id,
            database_path=database_path,
            request_timeout_seconds=timeout,
            verify_tls=_bool("PLATONUS_VERIFY_TLS", True),
            rich_grade_cards=_bool("RICH_GRADE_CARDS", False),
        )
