import time
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from app.automation import SubmissionError
from app.browser import BrowserSessions, ConnectedBrowser, IDLE_SECONDS, read_observer_code


class ConnectedBrowserTests(unittest.TestCase):
    def test_session_can_only_be_used_by_its_owner(self):
        sessions = BrowserSessions()
        owner = uuid4()
        page = MagicMock()
        page.is_closed.return_value = False
        session = ConnectedBrowser("test-session", owner, MagicMock(), page, None)
        sessions.sessions[session.token] = session
        self.assertIs(sessions.get(session.token, owner), session)
        with self.assertRaises(SubmissionError):
            sessions.get(session.token, uuid4())

    def test_authenticated_sessions_expire(self):
        sessions = BrowserSessions()
        owner = uuid4()
        page = MagicMock()
        page.is_closed.return_value = False
        session = ConnectedBrowser("expired-session", owner, MagicMock(), page, None, observer_code="RVBA")
        session.touched_at = time.monotonic() - IDLE_SECONDS - 1
        sessions.sessions[session.token] = session
        with self.assertRaises(SubmissionError):
            sessions.get(session.token, owner)

    def test_reads_observer_code_without_using_unrelated_profile_text(self):
        self.assertEqual(read_observer_code({"observer": {"obscode": "rvba"}}), "RVBA")
        self.assertIsNone(read_observer_code({"email": "person@example.com", "name": "Jane"}))
        self.assertIsNone(read_observer_code({"obscode": "none"}))


class PortalSessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sessions = BrowserSessions()
        self.page = MagicMock()
        self.page.url = "https://apps.aavso.org/v2/accounts/settings/"
        self.page.goto = AsyncMock()
        self.page.wait_for_url = AsyncMock()
        self.session = ConnectedBrowser("test-session", uuid4(), MagicMock(), self.page, None)

    def response(self, payload, status=200):
        response = MagicMock(ok=status == 200, status=status)
        response.json = AsyncMock(return_value=payload)
        return response

    async def test_v2_portal_session_is_established_before_reading_api_token(self):
        # The two portals have separate session cookies. The token endpoint
        # rejects even a valid Exosite login until the v2 SSO flow finishes.
        established = False
        async def finish_sso(pattern, **kwargs):
            nonlocal established
            self.assertIsNotNone(pattern.fullmatch(self.page.url))
            self.assertIsNone(pattern.fullmatch("https://apps.aavso.org/v2/accounts/auth0/login/callback/"))
            self.assertEqual(kwargs["wait_until"], "domcontentloaded")
            established = True
        self.page.wait_for_url.side_effect = finish_sso
        async def api(session, url, **kwargs):
            self.assertTrue(established)
            if url.endswith("/token/"):
                return self.response({"token": "private-api-token"})
            self.assertEqual(kwargs["headers"]["Authorization"], "Token private-api-token")
            return self.response({"obscode": "RVBA"})
        self.sessions.api_request = AsyncMock(side_effect=api)
        profile = await self.sessions.profile(self.session, include_equipment=False)
        self.page.goto.assert_awaited_once_with("https://apps.aavso.org/v2/accounts/settings/", wait_until="domcontentloaded", timeout=30_000)
        self.assertEqual(profile["observerCode"], "RVBA")
        self.assertNotIn("private-api-token", str(profile))

    async def test_stalled_portal_does_not_invent_a_verification_requirement(self):
        from playwright.async_api import TimeoutError
        self.page.wait_for_url.side_effect = TimeoutError("private callback parameters")
        self.sessions.api_request = AsyncMock()
        with self.assertRaises(SubmissionError) as error:
            await self.sessions.profile(self.session)
        self.assertIn("did not finish loading", error.exception.public_message)
        self.assertNotIn("verification", error.exception.public_message)
        self.assertNotIn("expired", error.exception.public_message)
        self.assertNotIn("private callback", error.exception.public_message)
        self.sessions.api_request.assert_not_awaited()

    async def test_token_endpoint_errors_are_distinct_from_session_expiry(self):
        for response in [self.response({}, 403), self.response({"detail": "private response"})]:
            self.sessions.api_request = AsyncMock(return_value=response)
            with self.assertRaises(SubmissionError) as error:
                await self.sessions.profile(self.session)
            self.assertNotIn("expired", error.exception.public_message)
            self.assertNotIn("private response", error.exception.public_message)

    async def test_portal_login_still_requires_the_expected_observer_identity(self):
        from app.models import SubmissionStatus
        self.session.expected_code = "RVBA"
        self.sessions.api_request = AsyncMock(side_effect=[self.response({"token": "private-api-token"}), self.response({"obscode": "OTHER"})])
        with self.assertRaises(SubmissionError) as error:
            await self.sessions.profile(self.session, include_equipment=False)
        self.assertEqual(error.exception.status, SubmissionStatus.INVALID_CREDENTIALS)
        self.assertIsNone(self.session.observer_code)
        self.assertNotIn("private-api-token", error.exception.public_message)


class ApiProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_wait_countdown_preserves_ten_second_spacing_between_requests(self):
        sessions = BrowserSessions()
        context = MagicMock()
        session = ConnectedBrowser("session", uuid4(), context, MagicMock(), None)
        now = 0.0
        requested_at = []
        async def fetch(*args, **kwargs):
            requested_at.append(now)
            self.assertNotIn("progress", kwargs)
            self.assertNotIn("percent", kwargs)
            return MagicMock()
        context.request.fetch = AsyncMock(side_effect=fetch)
        async def sleep(seconds):
            nonlocal now
            now += seconds
        progress = MagicMock()
        with patch("app.browser.time", SimpleNamespace(monotonic=lambda: now)), patch("app.browser.asyncio.sleep", side_effect=sleep):
            await sessions.api_request(session, "https://apps.aavso.org/v2/api/token/")
            await sessions.api_request(session, "https://apps.aavso.org/v2/api/accounts/obscode", progress=progress, percent=72, message="Reading your observer code")
        self.assertEqual(requested_at, [0.0, 10.0])
        messages = [call.args[1] for call in progress.call_args_list]
        self.assertIn("Reading your observer code in 10s (AAVSO requires a pause between requests)", messages)
        self.assertIn("Reading your observer code in 1s (AAVSO requires a pause between requests)", messages)
        self.assertEqual(messages[-1], "Reading your observer code")

    async def test_cancelling_during_the_wait_does_not_send_a_request(self):
        sessions = BrowserSessions()
        sessions.next_api_at = 10.0
        context = MagicMock()
        context.request.fetch = AsyncMock()
        session = ConnectedBrowser("session", uuid4(), context, MagicMock(), None)
        with patch("app.browser.time", SimpleNamespace(monotonic=lambda: 0.0)), patch("app.browser.asyncio.sleep", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await sessions.api_request(session, "https://apps.aavso.org/v2/api/accounts/obscode", progress=MagicMock())
        context.request.fetch.assert_not_awaited()
        self.assertFalse(sessions.api_lock.locked())


if __name__ == "__main__":
    unittest.main()

class AutomaticReauthenticationTests(unittest.IsolatedAsyncioTestCase):
    async def test_expired_portal_login_is_renewed_before_submission(self):
        from app.models import SubmissionStatus
        sessions = BrowserSessions()
        session = ConnectedBrowser("fixture", uuid4(), MagicMock(), MagicMock(), "TEST", observer_code="TEST")
        profile = {"observerCode": "TEST"}
        sessions.profile = AsyncMock(side_effect=[SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "expired"), profile])
        sessions.persist = AsyncMock()
        with patch("app.credentials.load", return_value={"observer_code": "TEST", "username": "user@example.com", "password": "saved-secret"}), patch("app.browser.authenticate", new_callable=AsyncMock) as login:
            self.assertEqual(await sessions.submission_profile(session), profile)
        login.assert_awaited_once_with(session.page, "user@example.com", "saved-secret", None)
        sessions.persist.assert_awaited_once_with(session, profile)

    async def test_credentials_for_a_different_observer_never_authenticate(self):
        from app.models import SubmissionStatus
        sessions = BrowserSessions()
        session = ConnectedBrowser("fixture", uuid4(), MagicMock(), MagicMock(), "TEST", observer_code="TEST")
        sessions.profile = AsyncMock(side_effect=SubmissionError(SubmissionStatus.INTERACTION_REQUIRED, "expired"))
        with patch("app.credentials.load", return_value={"observer_code": "OTHER"}), patch("app.browser.authenticate", new_callable=AsyncMock) as login:
            with self.assertRaises(SubmissionError):
                await sessions.submission_profile(session)
        login.assert_not_awaited()
