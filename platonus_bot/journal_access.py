"""Mini App onboarding and journal access for invited Telegram users."""

from dataclasses import asdict
from pathlib import Path
import re
import time

from .shared_journal import load_shared_journal
from .student_accounts import StudentAccounts

_TELEGRAM_ID = re.compile(r"[1-9][0-9]{0,15}")


def _telegram_id(value):
    if not isinstance(value, str) or not _TELEGRAM_ID.fullmatch(value):
        raise ValueError("Нужен числовой Telegram ID")
    return int(value)


def _text(request, key):
    value = request.get(key)
    if not isinstance(value, str):
        raise ValueError("Проверь поля формы")
    return value


class JournalAccess:
    def __init__(self, storage: StudentAccounts, owner_id, verify_credentials, load_journal):
        self.storage = storage
        self.owner_id = owner_id
        self.verify_credentials = verify_credentials
        self.load_journal = load_journal
        self._next_link = {}

    @classmethod
    def from_key_file(cls, key_path, database_path, owner_id, verify_credentials, load_journal):
        storage = StudentAccounts.from_key_file(
            database_path.with_name("student-accounts.sqlite3"), Path(key_path), owner_id,
        )
        return cls(storage, owner_id, verify_credentials, load_journal)

    def allowed(self, user):
        return user == self.owner_id or self.storage.is_invited(user)

    async def request(self, user, request):
        if not self.allowed(user):
            raise PermissionError("Приглашение не найдено")
        action = request.get("action")
        if action == "list":
            if user == self.owner_id:
                return {"owner": True, "students": [
                    {**asdict(profile), "telegram_id": str(profile.telegram_id)}
                    for profile in self.storage.shared_profiles(user)
                ]}
            return self.storage.link_status(user)
        if action == "invite":
            self.storage.invite(user, _telegram_id(request.get("student")), _text(request, "name"))
        elif action == "block":
            self.storage.block(user, _telegram_id(request.get("student")))
        elif action == "link":
            if user == self.owner_id:
                raise PermissionError("Аккаунт владельца задан в настройках бота")
            login = _text(request, "login").strip()
            password = _text(request, "password")
            if not 1 <= len(login) <= 256 or not 1 <= len(password) <= 1024 or not password.strip():
                raise ValueError("Укажи логин и пароль Platonus")
            now = time.monotonic()
            self._next_link = {key: until for key, until in self._next_link.items() if until > now}
            if user in self._next_link:
                raise ValueError("Попробуй снова через минуту")
            self._next_link[user] = now + 60
            await self.verify_credentials(login, password)
            self.storage.link(user, login, password)
        elif action == "share":
            self.storage.set_sharing(user, request.get("enabled"))
        elif action == "journal":
            student = _telegram_id(request["student"]) if "student" in request else user
            return await load_shared_journal(self.storage, user, student, self.load_journal)
        else:
            raise ValueError("Неизвестное действие")
        return {"ok": True}
