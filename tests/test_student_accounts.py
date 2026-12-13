from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock

from cryptography.fernet import Fernet

from platonus_bot.shared_journal import load_shared_journal
from platonus_bot.student_accounts import StudentAccounts, StudentProfile


class StudentAccountsTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "accounts.sqlite"
        self.key = Fernet.generate_key()
        self.accounts = StudentAccounts(self.path, self.key, owner_id=100)

    def test_sharing_is_explicit_and_revocable(self):
        self.accounts.invite(100, 200, "Анна")
        self.accounts.invite(100, 300, "Иван")
        self.accounts.link(200, "anna-demo", "example-password")
        self.assertEqual(self.accounts.for_viewer(200, 200).login, "anna-demo")
        self.assertIsNone(self.accounts.for_viewer(100, 200))
        self.assertIsNone(self.accounts.for_viewer(300, 200))
        self.accounts.set_sharing(200, True)
        reopened = StudentAccounts(self.path, self.key, owner_id=100)
        self.assertEqual(reopened.shared_profiles(100), [StudentProfile(200, "Анна")])
        self.assertEqual(reopened.for_viewer(100, 200).login, "anna-demo")
        reopened.set_sharing(200, False)
        self.assertIsNone(self.accounts.for_viewer(100, 200))
        self.assertIsNotNone(self.accounts.for_viewer(200, 200))

    def test_replacing_credentials_resets_consent_and_block_drops_access(self):
        self.accounts.invite(100, 200, "Анна")
        self.accounts.link(200, "old-login", "old-password")
        self.accounts.set_sharing(200, True)
        self.accounts.link(200, "new-login", "new-password")
        self.assertIsNone(self.accounts.for_viewer(100, 200))
        self.accounts.set_sharing(200, True)
        self.accounts.block(100, 200)
        self.assertFalse(self.accounts.is_invited(200))
        self.assertIsNone(self.accounts.for_viewer(200, 200))
        self.assertIsNone(self.accounts.for_viewer(100, 200))
        with self.assertRaises(PermissionError):
            self.accounts.link(200, "another", "password")
        self.accounts.invite(100, 200, "Анна")
        self.assertTrue(self.accounts.is_invited(200))
        self.assertIsNone(self.accounts.for_viewer(200, 200))

    def test_access_controls_and_encrypted_contents(self):
        with self.assertRaises(PermissionError):
            self.accounts.invite(200, 300, "Студент")
        with self.assertRaises(PermissionError):
            self.accounts.link(200, "fake", "fake")
        self.accounts.invite(100, 200, "Student unique name")
        self.accounts.link(200, "synthetic-login", "synthetic-password")
        with self.assertRaises(PermissionError):
            self.accounts.block(300, 200)
        with self.assertRaises(PermissionError):
            self.accounts.shared_profiles(300)
        raw = self.path.read_bytes()
        for secret in (b"Student unique name", b"synthetic-login", b"synthetic-password"):
            self.assertNotIn(secret, raw)
        self.assertNotIn("synthetic-password", repr(self.accounts.for_viewer(200, 200)))

    def test_key_file_must_be_private(self):
        file = self.path.with_name("key")
        file.write_bytes(self.key)
        file.chmod(0o644)
        with self.assertRaises(PermissionError):
            StudentAccounts.from_key_file(self.path, file, 100)
        file.chmod(0o600)
        StudentAccounts.from_key_file(self.path, file, 100)


class SharedJournalTests(IsolatedAsyncioTestCase):
    async def test_revoking_consent_while_loading_discards_the_result(self):
        with TemporaryDirectory() as directory:
            accounts = StudentAccounts(Path(directory) / "accounts.sqlite", Fernet.generate_key(), owner_id=100)
            accounts.invite(100, 200, "Анна")
            accounts.link(200, "student", "password")
            accounts.set_sharing(200, True)

            async def fetch(_):
                accounts.set_sharing(200, False)
                return {"grades": [90]}

            with self.assertRaises(PermissionError):
                await load_shared_journal(accounts, 100, 200, fetch)

            loader = AsyncMock(return_value={"grades": [90]})
            with self.assertRaises(PermissionError):
                await load_shared_journal(accounts, 100, 200, loader)
            loader.assert_not_awaited()
            self.assertEqual(await load_shared_journal(accounts, 200, 200, loader), {"grades": [90]})
