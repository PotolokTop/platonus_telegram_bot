from hashlib import sha256
import hmac
import json
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen
import unittest

from platonus_bot.grade_mini_app import GradeMiniApp, TTL, telegram_user_id


def sign(user_id, timestamp, token="fake:token"):
    data = {"auth_date": str(timestamp), "user": json.dumps({"id": user_id}), "query_id": "synthetic"}
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    key = hmac.digest(b"WebAppData", token.encode(), sha256)
    return urlencode(data | {"hash": hmac.digest(key, check.encode(), sha256).hex()})


class MiniAppTests(unittest.TestCase):
    def test_rejects_stale_and_modified_data(self):
        now = int(time.time())
        self.assertEqual(telegram_user_id(sign(123, now), "fake:token", now), 123)
        self.assertIsNone(telegram_user_id(sign(123, now - TTL - 1), "fake:token", now))
        self.assertIsNone(telegram_user_id(sign(123, now).replace("123", "456"), "fake:token", now))
        self.assertIsNone(telegram_user_id(sign(123, now) + "&query_id=second", "fake:token", now))

    def test_snapshot_requires_matching_signed_owner(self):
        app = GradeMiniApp("https://example.test/platonus/", "fake:token", lambda: 123)
        app.start(port=0)
        self.addCleanup(app.stop)
        button = app.button(123, {"student": "Тест", "subjects": []})
        view = parse_qs(urlsplit(button.web_app.url).query)["view"][0]
        address = f"http://127.0.0.1:{app.server.server_port}/platonus"
        with urlopen(address + "/app.js", timeout=3) as response:
            self.assertEqual(response.status, 200)

        def request(data):
            return Request(address + "/api/snapshot",
                           json.dumps({"view": view, "initData": data}).encode(),
                           {"Content-Type": "application/json"})

        now = int(time.time())
        for denied in ("", sign(456, now)):
            with self.assertRaises(HTTPError) as error:
                urlopen(request(denied), timeout=3)
            self.assertEqual(error.exception.code, 403)
        with urlopen(request(sign(123, now)), timeout=3) as response:
            self.assertEqual(json.load(response)["student"], "Тест")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
