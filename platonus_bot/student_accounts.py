"""Encrypted Platonus accounts and consent for the owner to view a journal."""

from base64 import urlsafe_b64decode
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field, replace
import hmac
import json
import os
import secrets
from pathlib import Path
import sqlite3

from cryptography.fernet import Fernet

from .models import GradeEntry
from .student_grade_monitor import StudentMonitorState


@dataclass(frozen=True, slots=True)
class StudentProfile:
    telegram_id: int
    name: str


@dataclass(frozen=True, slots=True)
class StudentAccount:
    profile: StudentProfile
    login: str = field(repr=False)
    password: str = field(repr=False)
    revision: str = field(default="", repr=False)


@dataclass(frozen=True, slots=True)
class _StudentRecord:
    telegram_id: int
    name: str
    login: str = field(default="", repr=False)
    password: str = field(default="", repr=False)
    blocked: bool = False
    share_with_owner: bool = False
    revision: str = field(default="", repr=False)

    def account(self) -> StudentAccount | None:
        if not self.blocked and self.login and self.password:
            return StudentAccount(StudentProfile(self.telegram_id, self.name), self.login, self.password, self.revision)
        return None


class StudentAccounts:
    """One account per invited Telegram ID. Callers supply the authenticated actor ID."""

    def __init__(self, path: Path, key: bytes, owner_id: int):
        self._validate_id(owner_id)
        self._owner_id = owner_id
        self._cipher = Fernet(key)
        self._index_key = hmac.digest(urlsafe_b64decode(key), b"platonus-student-index-v1", "sha256")
        self._path = path
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            if os.fstat(fd).st_mode & 0o077:
                raise PermissionError("Файл аккаунтов доступен другим пользователям системы")
        finally:
            os.close(fd)
        with self._transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS student_accounts (
                    lookup BLOB PRIMARY KEY,
                    payload BLOB NOT NULL
                ) WITHOUT ROWID
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS student_grade_monitor (
                    lookup BLOB PRIMARY KEY,
                    due REAL NOT NULL,
                    payload BLOB NOT NULL
                ) WITHOUT ROWID
            """)
            db.execute("CREATE INDEX IF NOT EXISTS student_grade_due ON student_grade_monitor(due)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS student_account_settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)
            """)


    @classmethod
    def from_key_file(cls, path: Path, key_path: Path, owner_id: int):
        fd = os.open(key_path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as key_file:
            if os.fstat(key_file.fileno()).st_mode & 0o077:
                raise PermissionError("Файл ключа доступен другим пользователям системы")
            key = key_file.read(128).strip()
        return cls(path, key, owner_id)

    @staticmethod
    def _validate_id(value: int) -> None:
        if type(value) is not int or value <= 0:
            raise ValueError("Требуется числовой Telegram ID")

    def _require_owner(self, actor_id: int):
        self._validate_id(actor_id)
        if actor_id != self._owner_id:
            raise PermissionError("Эта операция доступна владельцу бота")

    @contextmanager
    def _transaction(self, *, write=True) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def _lookup(self, telegram_id: int) -> bytes:
        self._validate_id(telegram_id)
        return hmac.digest(self._index_key, str(telegram_id).encode(), "sha256")

    def _decode(self, lookup: bytes, payload: bytes) -> _StudentRecord:
        row = _StudentRecord(**json.loads(self._cipher.decrypt(payload)))
        if not hmac.compare_digest(lookup, self._lookup(row.telegram_id)):
            raise ValueError("Запись аккаунта не совпадает с индексом")
        return row

    def _get(self, db: sqlite3.Connection, telegram_id: int) -> _StudentRecord | None:
        lookup = self._lookup(telegram_id)
        row = db.execute("SELECT payload FROM student_accounts WHERE lookup = ?", (lookup,)).fetchone()
        return self._decode(lookup, row[0]) if row else None

    def _save(self, db: sqlite3.Connection, record: _StudentRecord) -> None:
        payload = self._cipher.encrypt(json.dumps(asdict(record), ensure_ascii=False).encode())
        db.execute("""
            INSERT INTO student_accounts(lookup, payload) VALUES (?, ?)
            ON CONFLICT(lookup) DO UPDATE SET payload = excluded.payload
        """, (self._lookup(record.telegram_id), payload))

    def invite(self, actor_id: int, student_id: int, name: str) -> None:
        self._require_owner(actor_id)
        self._validate_id(student_id)
        name = name.strip()
        if not 1 <= len(name) <= 60 or student_id == self._owner_id:
            raise ValueError("Укажи имя и Telegram ID другого человека")
        with self._transaction() as db:
            row = self._get(db, student_id)
            if row is None or row.blocked:
                row = _StudentRecord(student_id, name)
            else:
                row = replace(row, name=name)
            self._save(db, row)

    def link(self, actor_id: int, login: str, password: str) -> None:
        login = login.strip()
        if not 1 <= len(login) <= 256 or not 1 <= len(password) <= 1024 or not password.strip():
            raise ValueError("Укажи логин и пароль Platonus")
        with self._transaction() as db:
            row = self._get(db, actor_id)
            if row is None or row.blocked:
                raise PermissionError("Аккаунт недоступен")
            same_credentials = row.login == login and row.password == password
            if not same_credentials:
                self._save_monitor(db, actor_id, StudentMonitorState())
            self._save(db, replace(
                row, login=login, password=password,
                share_with_owner=row.share_with_owner and same_credentials,
                revision=row.revision if same_credentials else secrets.token_hex(16),
            ))

    def set_sharing(self, actor_id: int, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError("Статус доступа должен быть явным")
        with self._transaction() as db:
            row = self._get(db, actor_id)
            if row is None or row.account() is None:
                raise PermissionError("Аккаунт недоступен")
            self._save(db, replace(row, share_with_owner=enabled))

    def block(self, actor_id: int, student_id: int) -> None:
        self._require_owner(actor_id)
        with self._transaction() as db:
            row = self._get(db, student_id)
            if row is not None:
                self._save(db, _StudentRecord(student_id, row.name, blocked=True))
                db.execute("DELETE FROM student_grade_monitor WHERE lookup = ?", (self._lookup(student_id),))


    def is_invited(self, actor_id: int) -> bool:
        with self._transaction(write=False) as db:
            row = self._get(db, actor_id)
            return row is not None and not row.blocked

    def link_status(self, actor_id: int) -> dict:
        with self._transaction(write=False) as db:
            row = self._get(db, actor_id)
            if row is None or row.blocked:
                raise PermissionError("Аккаунт недоступен")
            return {"linked": row.account() is not None, "shared": row.share_with_owner}

    def for_viewer(self, actor_id: int, student_id: int) -> StudentAccount | None:
        self._validate_id(actor_id)
        if actor_id != student_id and actor_id != self._owner_id:
            return None
        with self._transaction(write=False) as db:
            row = self._get(db, student_id)
            if row is None or (actor_id != student_id and not row.share_with_owner):
                return None
            return row.account()

    def shared_profiles(self, actor_id: int) -> list[StudentProfile]:
        self._require_owner(actor_id)
        profiles = []
        with self._transaction(write=False) as db:
            for lookup, payload in db.execute("SELECT lookup, payload FROM student_accounts"):
                row = self._decode(lookup, payload)
                if row.share_with_owner and row.account() is not None:
                    profiles.append(StudentProfile(row.telegram_id, row.name))
        return sorted(profiles, key=lambda profile: profile.name.casefold())

    def _save_monitor(self, db, student, state):
        payload = self._cipher.encrypt(json.dumps({"student": student, **asdict(state)}).encode())
        db.execute("""
            INSERT INTO student_grade_monitor(lookup, due, payload) VALUES (?, ?, ?)
            ON CONFLICT(lookup) DO UPDATE SET due = excluded.due, payload = excluded.payload
        """, (self._lookup(student), state.due, payload))

    def _read_monitor(self, lookup, payload):
        data = json.loads(self._cipher.decrypt(payload))
        if not hmac.compare_digest(lookup, self._lookup(data.pop("student"))):
            raise ValueError("Снимок журнала не совпадает с индексом")
        data["entries"] = tuple(GradeEntry(**entry) for entry in data["entries"])
        data["pending"] = tuple(data["pending"])
        return StudentMonitorState(**data)

    def next_monitor(self, now: float):
        with self._transaction(write=False) as db:
            row = db.execute("""
                SELECT a.lookup, a.payload, m.payload
                FROM student_grade_monitor AS m JOIN student_accounts AS a ON a.lookup = m.lookup
                WHERE m.due <= ? ORDER BY m.due, m.lookup LIMIT 1
            """, (now,)).fetchone()
            if row is None:
                return None
            lookup, account_payload, state_payload = row
            account = self._decode(lookup, account_payload).account()
            return (account, self._read_monitor(lookup, state_payload)) if account else None

    def save_monitor(self, account: StudentAccount, state: StudentMonitorState) -> bool:
        student = account.profile.telegram_id
        with self._transaction() as db:
            row = self._get(db, student)
            if row is None or row.account() != account:
                return False
            self._save_monitor(db, student, state)
            return True

    def enroll_existing_monitors(self):
        """Initialize linked accounts created before monitoring was enabled."""
        with self._transaction() as db:
            if db.execute("SELECT value FROM student_account_settings WHERE name = 'monitor_v1'").fetchone():
                return
            rows = db.execute("""
                SELECT a.lookup, a.payload FROM student_accounts AS a
                LEFT JOIN student_grade_monitor AS m ON a.lookup = m.lookup
                WHERE m.lookup IS NULL
            """).fetchall()
            for lookup, payload in rows:
                record = self._decode(lookup, payload)
                if record.account() is not None:
                    self._save_monitor(db, record.telegram_id, StudentMonitorState())
            db.execute("INSERT INTO student_account_settings VALUES ('monitor_v1', '1')")
