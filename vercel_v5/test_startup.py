import os
import unittest
from unittest.mock import AsyncMock, patch

os.environ.update(DATABASE_URL="jkihjjk", ADMIN_ID="invalid", BOT_TOKEN="invalid",
                  WEBAPP_BASE_URL="https://example.org", VERCEL_ENV="test")
from fastapi.testclient import TestClient
import app
from database import _normalise_database_url


class StartupTests(unittest.TestCase):
    def test_bad_config(self):
        with TestClient(app.app) as client:
            result = client.get("/")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["status"], "degraded")
            self.assertFalse(result.json()["database_configured"])
            self.assertNotIn("jkihjjk", result.text)
            self.assertEqual(client.post("/webhook").status_code, 503)
            self.assertEqual(client.get("/api/courses?section_key=all").status_code, 503)
            self.assertEqual(client.get("/api/cron/maintenance").status_code, 401)

    def test_urls(self):
        for scheme in ("postgres", "postgresql", "postgresql+asyncpg"):
            url, args = _normalise_database_url(scheme + "://u:p%40ss@host:6543/db?sslmode=require&channel_binding=require")
            self.assertEqual(url, "postgresql+asyncpg://u:p%40ss@host:6543/db")
            self.assertTrue(args["ssl"])
            self.assertEqual(args["statement_cache_size"], 0)

    def test_db_down(self):
        with patch.object(app, "_is_configured", return_value=True), patch.object(
            app, "ensure_ready", AsyncMock(side_effect=ConnectionError)
        ), TestClient(app.app) as client:
            self.assertEqual(client.get("/").json()["status"], "degraded")
            self.assertEqual(client.get("/api/courses?section_key=all").status_code, 503)


class WebhookTests(unittest.IsolatedAsyncioTestCase):
    async def test_preserve_livegram(self):
        from types import SimpleNamespace
        mock = AsyncMock()
        mock.get_webhook_info.return_value = SimpleNamespace(url="https://other.example/hook")
        with patch.object(app, "bot", mock):
            self.assertFalse(await app.configure_telegram())
        mock.set_webhook.assert_not_awaited()
        mock.delete_webhook.assert_not_awaited()
        mock.set_my_commands.assert_not_awaited()

    async def test_standby(self):
        with patch.multiple(app, _started=False, _preserve=True, _retry_at=0,
                            async_session=object(), _database_ready=False), patch.object(
                app, "ensure_ready", AsyncMock()), patch.object(app, "configure_telegram", AsyncMock()) as setup:
            self.assertEqual((await app.health())["status"], "standby")
            setup.assert_not_awaited()


class LegacyTests(unittest.TestCase):
    def test_csv(self):
        from legacy_users import read_ids
        self.assertEqual(read_ids(b"user_id,name\n123,x\n123,y\n567,z"), [123, 567])
        self.assertEqual(read_ids(b"123\n567"), [123, 567])
        for data in (b"", b"user_id\n-123", b"123\nxyz", b"phone,name\n123,x", b"0"):
            with self.assertRaises(ValueError):
                read_ids(data)

    def test_channel(self):
        from config import _backup_id
        self.assertEqual(_backup_id("https://t.me/example/", ""), "@example")
        self.assertEqual(_backup_id("https://t.me/+test", "-10012345"), -10012345)


class MigrationTests(unittest.IsolatedAsyncioTestCase):
    def test_encrypted_rows(self):
        import base64, json, zlib
        from profile_migration import Fernet, decode_rows
        key = Fernet(Fernet.generate_key())
        def pack(rows):
            return key.encrypt(base64.b64encode(zlib.compress(json.dumps(rows).encode()))).decode()
        row = [12, "example", "Name", False, None]
        self.assertEqual(decode_rows(key, pack([row])), {12: row})
        with self.assertRaises(ValueError):
            decode_rows(key, pack([row, row]))

    async def test_concurrent_start(self):
        from types import SimpleNamespace
        import hashlib
        b = AsyncMock()
        url = app.WEBAPP_BASE_URL + "/webhook"
        b.get_webhook_info.return_value = SimpleNamespace(url=url)
        sig = hashlib.sha1(f"{url}|{app.ALLOWED_UPDATES}|{app.WEBHOOK_SECRET}".encode()).hexdigest()
        with patch.object(app, "bot", b), patch.object(app, "claim_throttle", AsyncMock(return_value=False)), patch.object(
                app, "get_meta", AsyncMock(side_effect=[None, sig])):
            self.assertTrue(await app.configure_telegram())
        b.set_webhook.assert_not_awaited()

    async def test_wrong_target_during_registration(self):
        from types import SimpleNamespace
        b = AsyncMock()
        b.get_webhook_info.side_effect = [SimpleNamespace(url=""), SimpleNamespace(url="https://other.example/hook")]
        with patch.object(app, "bot", b), patch.object(app, "claim_throttle", AsyncMock(return_value=True)):
            self.assertFalse(await app.configure_telegram())
        b.set_webhook.assert_not_awaited()

    async def test_temporary_telegram_outage(self):
        b = AsyncMock()
        from aiogram.methods import GetWebhookInfo
        from types import SimpleNamespace
        b.get_webhook_info.side_effect = [
            app.TelegramNetworkError(method=GetWebhookInfo(), message="temporary"),
            SimpleNamespace(url="https://example.org/webhook")]
        with patch.object(app, "bot", b):
            self.assertEqual((await app.read_webhook()).url, "https://example.org/webhook")
        self.assertEqual(b.get_webhook_info.await_count, 2)
        b.set_webhook.assert_not_awaited()
