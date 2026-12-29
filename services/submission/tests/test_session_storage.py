import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from app import session_storage
from app.automation import SubmissionError
from app.browser import BrowserSessions, ConnectedBrowser
from app.connections import AavsoConnections


class PersistentSessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {"EXOPLANET_WORLD_AAVSO_SESSION_ROOT": self.temp.name})
        self.environment.start()
        self.owner = uuid4()
        self.token = "a" * 64
        self.profile = {"observerCode": "TEST", "equipment": []}
        self.state = {"cookies": [{"name": "app2_session", "value": "private-cookie"}], "origins": []}

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def session(self):
        context = MagicMock()
        context.close = AsyncMock()
        context.storage_state = AsyncMock(return_value=self.state)
        page = MagicMock()
        page.is_closed.return_value = False
        return ConnectedBrowser(self.token, self.owner, context, page, "TEST", observer_code="TEST")

    async def test_verified_browser_and_connection_restore_after_restart(self):
        original = BrowserSessions()
        await original.persist(self.session(), self.profile)
        path = session_storage.session_path(self.token)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("password", path.read_text())
        restarted = BrowserSessions()
        restored = self.session()
        restarted.create = AsyncMock(return_value=restored)
        async def create(*args, **kwargs):
            restarted.sessions[self.token] = restored
            return restored
        restarted.create.side_effect = create
        connections = AavsoConnections(restarted, Path("/unused"))
        attempt = await connections.restore(self.token, self.owner)
        self.assertEqual(attempt.profile, self.profile)
        self.assertEqual(attempt.state, "connected")
        self.assertEqual(restarted.create.call_args.kwargs["storage_state"], self.state)
        self.assertFalse(restarted.create.call_args.kwargs["navigate"])
        self.assertIsNone(restored.observer_identity)
        await connections.close()
        self.assertTrue(path.exists())
        await restarted.delete(self.token, self.owner)
        self.assertFalse(path.exists())

    async def test_wrong_owner_or_expired_session_cannot_restore(self):
        sessions = BrowserSessions()
        await sessions.persist(self.session(), self.profile)
        with self.assertRaises(SubmissionError):
            await sessions.restore(self.token, uuid4())
        session_storage.delete(self.token, str(uuid4()))
        path = session_storage.session_path(self.token)
        self.assertTrue(path.exists())
        saved = json.loads(path.read_text())
        saved["expires_at"] = time.time() - 1
        path.write_text(json.dumps(saved))
        with self.assertRaises(SubmissionError):
            await sessions.restore(self.token, self.owner)
        self.assertFalse(path.exists())
        self.assertIsNone(session_storage.session_path("../escape"))

    async def test_warm_session_skips_disk_and_checks_owner_and_expiry_during_cold_start(self):
        sessions = BrowserSessions()
        session = sessions.sessions[self.token] = self.session()
        with patch("app.credentials.save_device"):
            await sessions.persist(session, self.profile)
        async with sessions.restore_lock:
            with patch("app.session_storage.load", side_effect=AssertionError("unexpected disk read")):
                restored, profile = await asyncio.wait_for(sessions.restore(self.token, self.owner), 1)
                self.assertIs(restored, session)
                self.assertEqual(profile, self.profile)
                with self.assertRaises(SubmissionError):
                    await sessions.restore(self.token, uuid4())
                session.touched_at -= 24 * 60 * 60
                with self.assertRaises(SubmissionError):
                    await sessions.restore(self.token, self.owner)

    async def test_status_coalesces_writes_but_claim_saves_new_owner_immediately(self):
        from app import main
        sessions = BrowserSessions()
        connections = AavsoConnections(sessions, Path("/unused"))
        session = sessions.sessions[self.token] = self.session()
        with patch.object(main, "browser_sessions", sessions), patch.object(main, "connections", connections), \
                patch("app.credentials.save_device"), patch("app.credentials.delete"):
            await sessions.persist(session, self.profile)
            for _ in range(10):
                status = await main.connection_status(self.token, self.owner, None)
                self.assertEqual(status["profile"], self.profile)
            session.context.storage_state.assert_awaited_once()
            session.persisted_at -= main.STATUS_SAVE_INTERVAL
            await main.connection_status(self.token, self.owner, None, preload=True)
            async with session.lock:
                await main.connection_status(self.token, self.owner, None)
            session.context.storage_state.assert_awaited_once()
            await main.connection_status(self.token, self.owner, None)
            self.assertEqual(session.context.storage_state.await_count, 2)
            user = uuid4()
            await connections.claim(self.token, self.owner, user, "TEST")
            self.assertEqual(session.context.storage_state.await_count, 3)
            self.assertIsNone(session_storage.load(self.token, str(self.owner)))
            self.assertEqual(session_storage.load(self.token, str(user))["profile"], self.profile)
