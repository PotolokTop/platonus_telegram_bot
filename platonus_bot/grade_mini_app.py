"""Private, short-lived grade snapshots for the Telegram Mini App."""

from dataclasses import dataclass
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import logging
from pathlib import Path
import secrets
from threading import Lock, Thread
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

from telegram import InlineKeyboardButton, WebAppInfo

from .grade_charts import score_value, subject_title

LOGGER = logging.getLogger(__name__)
ASSETS = Path(__file__).with_name("miniweb")
TTL = 20 * 60


def telegram_user_id(init_data, bot_token, now):
    try:
        pairs = parse_qsl(init_data, strict_parsing=True, max_num_fields=32)
        data = dict(pairs)
        if len(pairs) != len(data):
            return None
        supplied = data.pop("hash")
        if len(supplied) != 64:
            return None
        message = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
        secret = hmac.digest(b"WebAppData", bot_token.encode(), sha256)
        expected = hmac.digest(secret, message.encode(), sha256).hex()
        if not hmac.compare_digest(expected, supplied):
            return None
        age = now - int(data["auth_date"])
        if not -30 <= age <= TTL:
            return None
        user_id = json.loads(data["user"])["id"]
        return user_id if type(user_id) is int and user_id > 0 else None
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def grade_data(student, subjects, grade_values):
    def number(raw):
        score = score_value(raw)
        return float(score) if score is not None else None

    result = []
    for subject, entries in subjects.items():
        values = grade_values(entries)
        final = number(values.get("Итоговая"))
        exam = number(values.get("Экзамен"))
        result.append({
            "title": subject_title(subject),
            "rk1": number(values.get("РК 1")),
            "rk2": number(values.get("РК 2")),
            "exam": None if exam == 0 and final is None else exam,
            "final": final,
            "history": [
                {"date": entry.record_date, "mark": entry.value,
                 "rating": entry.rating_number, "group": entry.lesson_group}
                for entry in sorted(entries, key=lambda entry: entry.record_date, reverse=True)
                if entry.record_date
            ],
        })
    return {"student": student, "subjects": result}


@dataclass(slots=True)
class Snapshot:
    user_id: int
    expires: float
    body: bytes


class GradeMiniApp:
    def __init__(self, url, bot_token, owner_id):
        self.url = url.rstrip("/") + "/" if url else ""
        if self.url:
            parsed = urlsplit(self.url)
            if parsed.scheme != "https" or not parsed.hostname or parsed.query or parsed.fragment or parsed.username:
                raise ValueError("GRADE_MINI_APP_URL должен быть адресом HTTPS без параметров.")
        self.bot_token = bot_token
        self.owner_id = owner_id
        self.snapshots = {}
        self.lock = Lock()
        self.server = None
        self.thread = None

    def button(self, owner, data):
        if self.server is None or owner is None or owner != self.owner_id():
            return None
        key = secrets.token_urlsafe(24)
        now = time.time()
        body = json.dumps(data, ensure_ascii=False).encode()
        with self.lock:
            self.snapshots = {k: entry for k, entry in self.snapshots.items() if entry.expires > now}
            if len(self.snapshots) >= 16:
                del self.snapshots[next(iter(self.snapshots))]
            self.snapshots[key] = Snapshot(owner, now + TTL, body)
        return InlineKeyboardButton("Открыть оценки", web_app=WebAppInfo(self.url + "?" + urlencode({"view": key})))

    def start(self, port=8766):
        if not self.url or self.server is not None:
            return
        view = self
        prefix = urlsplit(self.url).path.rstrip("/")
        files = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/app.js": ("app.js", "text/javascript; charset=utf-8"),
            "/app.css": ("app.css", "text/css; charset=utf-8"),
        }

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(10)
                super().setup()

            def log_message(self, fmt, *args):
                return

            def route(self):
                path = urlsplit(self.path).path
                if prefix and (path == prefix or path.startswith(prefix + "/")):
                    path = path[len(prefix):] or "/"
                return path

            def respond(self, status, body, kind="application/json; charset=utf-8"):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy",
                    "default-src 'none'; script-src 'self' https://telegram.org; "
                    "style-src 'self' 'unsafe-inline'; connect-src 'self'; base-uri 'none'; "
                    "frame-ancestors 'self' https://web.telegram.org")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                asset = files.get(self.route())
                if asset is None:
                    self.respond(404, b"{}")
                    return
                name, kind = asset
                self.respond(200, (ASSETS / name).read_bytes(), kind)

            def do_POST(self):
                if self.route() != "/api/snapshot":
                    self.respond(404, b"{}")
                    return
                try:
                    size = int(self.headers.get("Content-Length", 0))
                    if not 0 < size <= 12000 or self.headers.get_content_type() != "application/json":
                        raise ValueError
                    request = json.loads(self.rfile.read(size))
                    init_data, key = request["initData"], request["view"]
                    if not isinstance(init_data, str) or not isinstance(key, str):
                        raise ValueError
                except (KeyError, TypeError, ValueError, TimeoutError):
                    self.respond(400, b"{}")
                    return
                now = time.time()
                user = telegram_user_id(init_data, view.bot_token, now)
                if user is None or user != view.owner_id():
                    self.respond(403, b"{}")
                    return
                with view.lock:
                    entry = view.snapshots.get(key)
                if entry is None or entry.user_id != user or entry.expires <= now:
                    self.respond(404, b"{}")
                    return
                self.respond(200, entry.body)

        self.server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        self.thread = Thread(target=self.server.serve_forever, name="grade-mini-app", daemon=True)
        self.thread.start()
        LOGGER.info("Mini App для оценок запущена на локальном порту контейнера")

    def stop(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
            self.thread.join()
            self.thread = None
