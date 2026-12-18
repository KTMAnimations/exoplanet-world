import asyncio
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from pydantic import SecretStr

from app.automation import SubmissionError
from app.connections import AavsoConnections
from app.models import SubmissionStatus


class ConnectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.owner = uuid4()
        self.browsers = MagicMock()
        self.browsers.sessions = {}
        self.session = MagicMock()
        self.session.lock = asyncio.Lock()
        self.session.observer_code = "RVBA"
        self.browsers.create = AsyncMock(return_value=self.session)
        self.browsers.get.return_value = self.session
        self.browsers.delete = AsyncMock()
        self.browsers.persist = AsyncMock()
        self.browsers.profile = AsyncMock(return_value={"observerCode": "RVBA", "observer": {}, "equipment": []})
        self.connections = AavsoConnections(self.browsers, Path("/work"))

    async def asyncTearDown(self):
        await self.connections.close()

    async def test_saved_login_resumes_only_its_verified_observer_account(self):
        saved = {"username": "observer@example.com", "password": "saved-private-password", "observer_code": "RVBA"}
        self.connections.start = AsyncMock()
        with patch("app.credentials.load", return_value=saved):
            await self.connections.resume(self.owner, "RVBA")
            self.connections.start.assert_awaited_once()
            args = self.connections.start.call_args
            self.assertEqual(args.args[0], self.owner)
            self.assertEqual(args.args[2].get_secret_value(), saved["password"])
            self.assertTrue(args.kwargs["remember_login"])
            with self.assertRaises(SubmissionError):
                await self.connections.resume(self.owner, "OTHER")
        self.assertEqual(self.connections.start.await_count, 1)

    async def test_renewing_a_remembered_login_starts_from_its_saved_aavso_cookies(self):
        saved = {"username": "observer@example.com", "password": "saved-private-password", "observer_code": "RVBA"}
        device = {"cookies": [{"name": "auth0", "value": "x", "domain": "auth.aavso.org"}], "origins": []}
        with patch("app.credentials.load", return_value=saved), patch("app.credentials.load_device", return_value=device) as remembered, \
                patch("app.credentials.save"), patch("app.connections.authenticate", new_callable=AsyncMock):
            attempt = await self.connections.resume(self.owner, "RVBA")
            await attempt.task
        remembered.assert_called_once_with(self.owner, "observer@example.com")
        self.assertEqual(self.browsers.create.call_args.kwargs["storage_state"], device)
        self.assertEqual(attempt.state, "connected")
        self.assertFalse(self.browsers.profile.call_args.kwargs["include_equipment"])

    async def test_renewing_a_remembered_login_offers_its_saved_observer_lookup_for_the_live_token_check(self):
        import time
        from app import credentials
        saved = {"username": "observer@example.com", "password": "saved-private-password", "observer_code": "RVBA"}
        lookup = {"token_sha256": "ab" * 32, "code": "RVBA", "payload": {"obscode": "RVBA"}, "checked_at": time.time() - 3 * 86400}
        for stored, kept in ((lookup, True), ({**lookup, "code": "OTHER"}, False),
                             ({**lookup, "checked_at": time.time() - credentials.DEVICE_SECONDS - 60}, False), (None, False)):
            with self.subTest(stored=stored), patch("app.credentials.load", return_value=saved), patch("app.credentials.load_device", return_value=None), \
                    patch("app.credentials.load_identity", return_value=stored), patch("app.credentials.save"), \
                    patch("app.connections.authenticate", new_callable=AsyncMock):
                self.session.observer_identity = "unset"
                attempt = await self.connections.resume(self.owner, "RVBA")
                await attempt.task
                await self.connections.delete(attempt.token, self.owner)
                identity = self.session.observer_identity
                self.assertEqual(identity is not None, kept)
                if kept:
                    # Three days old: still offered for a remembered device, and only ever
                    # used when AAVSO's live token has this digest.
                    self.assertEqual((identity.code, identity.token_digest, identity.max_age), ("RVBA", bytes.fromhex("ab" * 32), credentials.DEVICE_SECONDS))

    async def test_a_typed_password_never_signs_in_from_saved_cookies(self):
        with patch("app.credentials.load_device") as remembered, patch("app.connections.authenticate", new_callable=AsyncMock):
            attempt = await self.connections.start(self.owner, "observer@example.com", SecretStr("typed-password"), "RVBA", None, remember_login=True)
            await attempt.task
        remembered.assert_not_called()
        self.assertIsNone(self.browsers.create.call_args.kwargs["storage_state"])
        with patch("app.credentials.load_identity") as lookup, patch("app.connections.authenticate", new_callable=AsyncMock):
            attempt = await self.connections.start(self.owner, "observer@example.com", SecretStr("typed-password"), "RVBA", None, remember_login=True)
            await attempt.task
        lookup.assert_not_called()

    async def test_authenticates_on_the_backend_without_exposing_credentials_or_browser_controls(self):
        with patch("app.connections.authenticate", new_callable=AsyncMock) as login:
            attempt = await self.connections.start(self.owner, "observer", SecretStr("private-password"), "RVBA", None)
            await attempt.task
        login.assert_awaited_once()
        self.assertEqual(login.call_args.args[1:3], ("observer", "private-password"))
        self.browsers.create.assert_awaited_once_with(self.owner, "RVBA", token=attempt.token, navigate=False, storage_state=None)
        self.assertEqual(attempt.state, "connected")
        self.assertEqual(attempt.profile["observerCode"], "RVBA")
        self.assertFalse(self.browsers.profile.call_args.kwargs["include_equipment"])
        self.assertTrue(self.browsers.profile.call_args.kwargs["after_login"])
        status = attempt.public_status()
        self.assertTrue(status["connected"])
        for key in ("password", "username", "image", "page", "context", "profile"):
            self.assertNotIn(key, status)
        self.assertNotIn("private-password", repr(attempt))

    async def test_creating_an_account_is_passed_to_sign_in_only_when_asked(self):
        with patch("app.connections.authenticate", new_callable=AsyncMock) as login:
            attempt = await self.connections.start(self.owner, "new@example.org", SecretStr("password"), None, None, create_account=True)
            await attempt.task
            self.assertEqual(login.call_args.kwargs, {"create_account": True})
            self.assertFalse(self.browsers.profile.call_args.kwargs["include_equipment"])
            attempt = await self.connections.start(self.owner, "new@example.org", SecretStr("password"), None, None)
            await attempt.task
            self.assertEqual(login.call_args.kwargs, {})

    async def test_portal_and_observer_code_progress_reaches_the_connection_status(self):
        async def profile(session, **kwargs):
            progress = kwargs["progress"]
            progress(65, "Opening your AAVSO account portal")
            attempt = next(iter(self.connections.attempts.values()))
            self.assertEqual(attempt.public_status()["message"], "Opening your AAVSO account portal")
            progress(72, "Reading your observer code in 8s (AAVSO requires a pause between requests)")
            self.assertIn("observer code in 8s", attempt.public_status()["message"])
            return {"observerCode": "RVBA", "observer": {}, "equipment": []}
        self.browsers.profile.side_effect = profile
        with patch("app.connections.authenticate", new_callable=AsyncMock):
            attempt = await self.connections.start(self.owner, "observer", SecretStr("password"), None, None)
            await attempt.task
        self.assertEqual(attempt.state, "connected")

    async def test_incorrect_password_returns_an_inline_safe_error_and_closes_the_session(self):
        error = SubmissionError(SubmissionStatus.INVALID_CREDENTIALS, "Incorrect AAVSO username or password. Check both and try again.")
        with patch("app.connections.authenticate", new=AsyncMock(side_effect=error)):
            attempt = await self.connections.start(self.owner, "observer", SecretStr("bad-password"), None, None)
            await attempt.task
        self.assertEqual(attempt.state, "failed")
        self.assertEqual(attempt.error_code, "invalid_credentials")
        self.assertIn("Incorrect", attempt.message)
        self.assertIsNone(attempt.profile)
        self.browsers.delete.assert_awaited_with(attempt.token, self.owner)

    async def test_verification_is_reported_without_bypassing_it(self):
        with patch("app.connections.authenticate", new=AsyncMock(side_effect=SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "AAVSO requires additional verification."))):
            attempt = await self.connections.start(self.owner, "observer", SecretStr("password"), None, None)
            await attempt.task
        self.assertEqual(attempt.error_code, "interaction_required")
        self.assertFalse(attempt.public_status()["connected"])

    async def test_another_owner_cannot_read_or_cancel_a_connection(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def login(*args):
            started.set()
            await release.wait()
        with patch("app.connections.authenticate", new=login):
            attempt = await self.connections.start(self.owner, "observer", SecretStr("password"), None, None)
            await started.wait()
            with self.assertRaises(SubmissionError):
                self.connections.get(attempt.token, uuid4())
            await self.connections.delete(attempt.token, uuid4())
            self.assertFalse(attempt.task.done())
            release.set()
            await attempt.task

    async def test_cancel_stops_the_sign_in_task_and_discards_its_session(self):
        started = asyncio.Event()
        async def login(*args):
            started.set()
            await asyncio.Event().wait()
        with patch("app.connections.authenticate", new=login):
            attempt = await self.connections.start(self.owner, "observer", SecretStr("password"), None, None)
            await started.wait()
            await self.connections.delete(attempt.token, self.owner)
        self.assertTrue(attempt.task.cancelled())
        self.assertNotIn(attempt.token, self.connections.attempts)
        self.browsers.delete.assert_awaited_with(attempt.token, self.owner)

    async def test_login_with_an_observation_only_verifies_identity_without_preparing_setup(self):
        job = uuid4()
        with patch("app.connections.authenticate", new_callable=AsyncMock):
            attempt = await self.connections.start(self.owner, "observer", SecretStr("password"), None, job)
            await attempt.task
        self.assertEqual(attempt.state, "connected")
        self.assertEqual(attempt.profile["observerCode"], "RVBA")
        self.assertIsNone(attempt.profile["setup"])
        self.browsers.profile.assert_awaited_once()
        self.assertFalse(self.browsers.profile.call_args.kwargs["include_equipment"])
        self.session.page.assert_not_called()
        self.assertEqual(attempt.percent, 100)

    async def test_reuses_a_valid_session_without_asking_for_the_password_again(self):
        with patch("app.connections.authenticate", new_callable=AsyncMock) as login:
            attempt = await self.connections.start(self.owner, "observer", SecretStr("password"), None, None)
            await attempt.task
            await self.connections.prepare(attempt.token, self.owner, uuid4())
            await attempt.task
        login.assert_awaited_once()
        self.assertEqual(attempt.state, "connected")
        self.assertIsNone(attempt.profile["setup"])
        self.assertFalse(self.browsers.profile.call_args.kwargs["after_login"])

    async def test_verified_login_is_claimed_by_canonical_account_and_old_owner_loses_access(self):
        with patch("app.connections.authenticate", new_callable=AsyncMock):
            attempt = await self.connections.start(self.owner, "observer", SecretStr("password"), None, None)
            await attempt.task
        canonical = uuid4()
        await self.connections.claim(attempt.token, self.owner, canonical, "RVBA")
        self.assertEqual(attempt.owner_id, canonical)
        self.assertEqual(self.session.owner_id, canonical)
        self.assertEqual(self.session.expected_code, "RVBA")
        self.assertIs(self.connections.get(attempt.token, canonical), attempt)
        with self.assertRaises(SubmissionError):
            self.connections.get(attempt.token, self.owner)

    async def test_claim_requires_matching_verified_observer_code_and_original_owner(self):
        with patch("app.connections.authenticate", new_callable=AsyncMock):
            attempt = await self.connections.start(self.owner, "observer", SecretStr("password"), None, None)
            await attempt.task
        for owner, code in [(uuid4(), "RVBA"), (self.owner, "OTHER")]:
            with self.assertRaises(SubmissionError):
                await self.connections.claim(attempt.token, owner, uuid4(), code)
        self.assertEqual(attempt.owner_id, self.owner)
        attempt.state = "failed"
        with self.assertRaises(SubmissionError):
            await self.connections.claim(attempt.token, self.owner, uuid4(), "RVBA")

    async def test_failed_login_can_be_retried_but_rate_limit_is_not_reset_by_deletion(self):
        with patch("app.connections.authenticate", new=AsyncMock(side_effect=SubmissionError(SubmissionStatus.INVALID_CREDENTIALS, "Incorrect password"))):
            for _ in range(5):
                attempt = await self.connections.start(self.owner, "observer", SecretStr("password"), None, None)
                await attempt.task
            with self.assertRaises(SubmissionError) as error:
                await self.connections.start(self.owner, "observer", SecretStr("password"), None, None)
        self.assertIn("15 minutes", error.exception.public_message)


if __name__ == "__main__":
    unittest.main()
