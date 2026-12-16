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


class OwnerMenuTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_menu_uses_a_separate_https_origin(self):
        from unittest.mock import AsyncMock

        app = GradeMiniApp(
            "https://private.example.test/platonus/", "fake:token", lambda: 123,
            shared_url="https://public.example.test/platonus/",
        )
        app.server = object()
        app.set_owner_provider(AsyncMock())
        bot = AsyncMock()
        await app.install_menu(bot)
        await app.install_menu(bot, student_id=456)
        owner, guest = bot.set_chat_menu_button.await_args_list
        self.assertEqual(owner.kwargs["menu_button"].web_app.url, "https://private.example.test/platonus/")
        self.assertEqual(guest.kwargs["menu_button"].web_app.url, "https://public.example.test/platonus/")

    async def test_menu_loads_without_view_and_does_not_authorize_other_users(self):
        from asyncio import to_thread
        from unittest.mock import AsyncMock

        app = GradeMiniApp("https://example.test/platonus/", "fake:token", lambda: 123)
        provider = AsyncMock(return_value={"student": "Тест", "subjects": []})
        app.set_owner_provider(provider)
        app.start(port=0)
        self.addAsyncCleanup(to_thread, app.stop)
        bot = AsyncMock()
        await app.install_menu(bot)
        self.assertEqual(bot.set_chat_menu_button.await_args.kwargs["chat_id"], 123)
        self.assertEqual(bot.set_chat_menu_button.await_args.kwargs["menu_button"].text, "Журнал")

        def read(user):
            address = f"http://127.0.0.1:{app.server.server_port}/platonus/api/snapshot"
            request = Request(address, json.dumps({"initData": sign(user, int(time.time()))}).encode(),
                              {"Content-Type": "application/json"})
            with urlopen(request, timeout=3) as response:
                return json.load(response)

        with self.assertRaises(HTTPError) as error:
            await to_thread(read, 456)
        self.assertEqual(error.exception.code, 403)
        provider.assert_not_awaited()
        self.assertEqual((await to_thread(read, 123))["student"], "Тест")
        self.assertEqual((await to_thread(read, 123))["student"], "Тест")
        provider.assert_awaited_once()


class AccountMenuTests(unittest.IsolatedAsyncioTestCase):
    async def test_invite_link_share_revoke_and_block_over_http(self):
        from asyncio import to_thread
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import AsyncMock

        from cryptography.fernet import Fernet
        from platonus_bot.journal_access import JournalAccess
        from platonus_bot.student_accounts import StudentAccounts

        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        accounts = StudentAccounts(Path(folder.name) / "accounts.sqlite", Fernet.generate_key(), 100)
        app = GradeMiniApp("https://example.test/platonus/", "fake:token", lambda: 100)
        verify = AsyncMock()
        loader = AsyncMock(return_value={"student": "Тест", "subjects": [{"rk1": 90}]})
        app.accounts = JournalAccess(accounts, 100, verify, loader)
        app.set_owner_provider(AsyncMock())
        app.start(port=0)
        self.addAsyncCleanup(to_thread, app.stop)

        def send(user, action, data):
            address = f"http://127.0.0.1:{app.server.server_port}/platonus/api/accounts"
            payload = {"initData": sign(user, int(time.time())), "action": action, **data}
            request = Request(address, json.dumps(payload).encode(), {"Content-Type": "application/json"})
            try:
                with urlopen(request, timeout=3) as response:
                    return response.status, json.load(response)
            except HTTPError as error:
                with error:
                    return error.code, json.load(error)

        async def call(user, action, status, **data):
            code, payload = await to_thread(send, user, action, data)
            self.assertEqual(code, status)
            return payload

        await call(200, "list", 403)
        await call(100, "invite", 200, student="200", name="Друг")
        await call(200, "invite", 403, student="300", name="Чужой")
        await call(200, "link", 200, login="test-login", password="test-password")
        verify.assert_awaited_once_with("test-login", "test-password")
        await call(100, "journal", 403, student="200")
        await call(200, "share", 400, enabled="false")
        await call(200, "share", 200, enabled=True)
        self.assertEqual((await call(100, "list", 200))["students"], [{"telegram_id": "200", "name": "Друг"}])
        await call(100, "journal", 200, student="200")
        await call(200, "share", 200, enabled=False)
        await call(100, "journal", 403, student="200")
        await call(200, "journal", 200)
        await call(100, "block", 200, student="200")
        await call(200, "journal", 403)
