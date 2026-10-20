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
        self.environment = patch.dict(os.environ, {"EXORELAY_AAVSO_SESSION_ROOT": self.temp.name})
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
