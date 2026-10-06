import time
import unittest
from unittest.mock import AsyncMock, MagicMock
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

    async def test_portal_verification_does_not_claim_that_a_fresh_session_expired(self):
        from playwright.async_api import TimeoutError
        self.page.wait_for_url.side_effect = TimeoutError("private callback parameters")
        self.sessions.api_request = AsyncMock()
        with self.assertRaises(SubmissionError) as error:
            await self.sessions.profile(self.session)
        self.assertIn("verification", error.exception.public_message)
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


if __name__ == "__main__":
    unittest.main()
