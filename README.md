# Platonus Telegram Bot

[![CI](https://github.com/PotolokTop/platonus_telegram_bot/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/PotolokTop/platonus_telegram_bot/actions/workflows/ci.yml)
[![MIT License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

Персональный бот для студентов. Напоминает об экзаменах **за сутки**, показывает оценки по РК и хранит расписание семестра на случай сбоя Platonus. Проверен на Platonus КарТУ им. Абылкаса Сагинова.

| Команда | Что показывает |
| --- | --- |
| `/exams` | Даты, время и аудитории экзаменов. Переносы и отмены бот сообщает сам. |
| `/today`, `/tomorrow`, `/week` | Расписание занятий. При сбое бот берёт сохранённую копию и показывает её дату. |
| `/grades` | РК1, РК2, их среднее, экзамен и итог. Кнопка предмета открывает историю оценок по датам и РК. |
| `/umkd`, `/umkdall` | Опубликованные PDF по предметам и архив материалов семестра. |
| `/next`, `/export` | Ближайшая пара и выгрузка расписания в календарь. |
| `/settings`, `/status` | Настройки напоминаний и состояние синхронизации. |

## Запуск

Понадобятся Docker с Compose, токен от [@BotFather](https://t.me/BotFather) и учётная запись студента в Platonus.

```sh
git clone https://github.com/PotolokTop/platonus_telegram_bot.git
cd platonus_telegram_bot
install -m 600 .env.example .env
```

В `.env` заполни `TELEGRAM_BOT_TOKEN`, `PLATONUS_LOGIN` и `PLATONUS_PASSWORD`. Для другой установки Platonus укажи её адрес в `PLATONUS_BASE_URL`. У разных вузов доступные функции могут отличаться.

Укажи свой Telegram ID в `OWNER_CHAT_ID`. Если ID неизвестен, сгенерируй код командой `openssl rand -hex 24` и запиши его в `BOT_BIND_CODE`.

```sh
docker compose up -d --build
```

В личном чате с ботом отправь `/start`. При настройке через код отправь `/start КОД`. Меню открывается командой `/menu`. Контейнеру достаточно исходящего доступа к Telegram и Platonus. Входящие порты открывать не нужно.

## Данные и дополнительные аккаунты

База SQLite хранится в `data/`, журналы работы — в `logs/`. При обновлении сохрани эти каталоги и `.env`. Для резервного копирования рабочей базы используй SQLite Backup API или останови контейнер перед копированием.

Дополнительные аккаунты можно добавить в `accounts/students.json` с правами `600`. Пример с вымышленными данными:

```json
[
  {
    "name": "Студент",
    "login": "demo_student",
    "password": "example_only"
  }
]
```

Доступ есть только у владельца бота в личном чате. Добавляй аккаунты с согласия их владельцев. Автоматические уведомления об оценках относятся к основному аккаунту. Остальные можно выбирать в `/grades`.

УМКД по умолчанию берутся за текущий семестр. Для ручного выбора есть `PLATONUS_UMKD_YEAR` и `PLATONUS_UMKD_TERM`. Даты рубежного контроля можно задать в `accounts/rk-calendar.json`:

```json
{
  "2026:1": {
    "1": ["2026-10-19", "2026-10-24"],
    "2": ["2026-12-07", "2026-12-12"]
  }
}
```

Номер РК бот берёт из журнала. Даты в примере — из [академического календаря КарТУ](https://www.kstu.kz/studentu/?lang=ru).

## Разработка

Релизы выходят из `master` и помечаются тегами `vX.Y.Z`. Изменения и бета-версии идут в [`dev`](https://github.com/PotolokTop/platonus_telegram_bot/tree/dev). Открывай обычные pull request в `dev`. Готовый релиз переносится в `master` отдельным pull request после прохождения CI.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests
```

Тестам не нужен токен Telegram. При запуске второго экземпляра используй отдельный токен и отдельную базу.

## Авторство и лицензия

Проект ведёт [PotolokTop](https://github.com/PotolokTop). Исходный код распространяется по [лицензии MIT](LICENSE). Лицензии библиотек перечислены в [THIRD_PARTY.md](THIRD_PARTY.md). Это независимый проект для работы со студенческим аккаунтом Platonus.
