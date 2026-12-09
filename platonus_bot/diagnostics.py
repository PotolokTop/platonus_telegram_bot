from __future__ import annotations

import asyncio
from datetime import datetime

from .config import Config, ConfigError
from .platonus import PlatonusClient, PlatonusError


async def diagnose() -> int:
    try:
        config = Config.from_env()
    except ConfigError as exc:
        print(f"Настройка: ОШИБКА — {exc}")
        return 2

    client = PlatonusClient(
        config.platonus_base_url,
        config.platonus_login,
        config.platonus_password,
        language_code=config.language_code,
        language_id=config.language_id,
        timeout_seconds=config.request_timeout_seconds,
        verify_tls=config.verify_tls,
        timezone=config.timezone,
    )
    try:
        print("Авторизация: проверка...")
        await client.login()
        print("Авторизация: OK")

        today = datetime.now(config.timezone).date()
        week = await client.get_week_schedule(today)
        lesson_count = sum(len(items) for items in week.days.values())
        print(f"Расписание: OK — неделя {week.week_number}, занятий {lesson_count}")

        exams = await client.get_exams()
        print(f"Экзамены: OK — записей {len(exams)}")

        grades = await client.get_grades()
        subjects = len({grade.subject for grade in grades})
        print(f"Журнал: OK — предметов {subjects}, значений оценок {len(grades)}")
        return 0
    except PlatonusError as exc:
        print(f"Проверка: ОШИБКА — {exc}")
        return 1
    finally:
        await client.close()


def main() -> None:
    raise SystemExit(asyncio.run(diagnose()))


if __name__ == "__main__":
    main()
