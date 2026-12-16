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
