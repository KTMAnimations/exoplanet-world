import time
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from app.automation import SubmissionError
from app.browser import BrowserSessions, ConnectedBrowser, IDLE_SECONDS, OBSERVER_CACHE_SECONDS, read_observer_code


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
        self.page.locator.return_value.count = AsyncMock(return_value=1)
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

    async def test_fresh_login_reuses_ready_portal_but_still_verifies_the_live_identity(self):
        self.sessions.api_request = AsyncMock(side_effect=self.observer_api())
        with patch("app.browser.verify_if_needed", new_callable=AsyncMock) as check:
            profile = await self.sessions.profile(self.session, after_login=True, include_equipment=False)
        check.assert_awaited_once_with(self.page)
        self.page.goto.assert_not_awaited()
        self.page.wait_for_url.assert_awaited_once()
        self.assertEqual(profile["observerCode"], "RVBA")
        self.assertEqual([call.args[1].split("/api/")[1] for call in self.sessions.api_request.await_args_list],
                         ["token/", "accounts/obscode"])

    async def test_incomplete_settings_after_sign_in_still_requires_portal_navigation(self):
        self.page.locator.return_value.count.return_value = 0
        self.sessions.api_request = AsyncMock(side_effect=self.observer_api())
        await self.sessions.profile(self.session, after_login=True, include_equipment=False)
        self.page.goto.assert_awaited_once_with("https://apps.aavso.org/v2/accounts/settings/", wait_until="domcontentloaded", timeout=30_000)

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

    def observer_api(self, token="private-api-token", code="RVBA"):
        async def request(session, url, **kwargs):
            if url.endswith("/token/"):
                return self.response({"token": token})
            if url.endswith("/obscode"):
                return self.response({"obscode": code})
            if url.endswith("/equipment"):
                return self.response([{"id": "equipment"}])
            self.fail(f"Unexpected API request: {url}")
        return request

    def code_reads(self):
        return sum(call.args[1].endswith("/obscode") for call in self.sessions.api_request.await_args_list)

    async def test_sign_in_setup_and_submission_reuse_identity_but_recheck_the_live_account(self):
        self.sessions.api_request = AsyncMock(side_effect=self.observer_api())
        signed_in = await self.sessions.profile(self.session)
        prepared = await self.sessions.profile(self.session, include_equipment=False)
        submitted = await self.sessions.submission_profile(self.session)
        self.assertEqual([p["observerCode"] for p in [signed_in, prepared, submitted]], ["RVBA"] * 3)
        self.assertEqual(self.code_reads(), 1)
        self.assertEqual(sum(call.args[1].endswith("/token/") for call in self.sessions.api_request.await_args_list), 3)
        self.assertEqual(signed_in["equipment"], [{"id": "equipment"}])
        self.assertNotIn("private-api-token", str(submitted))
        self.assertNotIn("observer_identity", repr(self.session))

    async def test_cache_hits_do_not_extend_the_identity_verification_period(self):
        self.sessions.api_request = AsyncMock(side_effect=self.observer_api())
        now = 100.0
        with patch("app.browser.time", SimpleNamespace(monotonic=lambda: now)):
            await self.sessions.profile(self.session, include_equipment=False)
            now += OBSERVER_CACHE_SECONDS - 1
            await self.sessions.profile(self.session, include_equipment=False)
            self.assertEqual(self.code_reads(), 1)
            now += 2
            await self.sessions.profile(self.session, include_equipment=False)
            self.assertEqual(self.code_reads(), 2)

    async def test_changed_account_token_requires_a_fresh_observer_check_and_rejects_mismatch(self):
        from app.models import SubmissionStatus
        self.session.expected_code = "RVBA"
        self.sessions.api_request = AsyncMock(side_effect=self.observer_api())
        await self.sessions.profile(self.session, include_equipment=False)
        self.sessions.api_request.side_effect = self.observer_api("different-private-token", "OTHER")
        with self.assertRaises(SubmissionError) as error:
            await self.sessions.profile(self.session, include_equipment=False)
        self.assertEqual(error.exception.status, SubmissionStatus.INVALID_CREDENTIALS)
        self.assertEqual(self.code_reads(), 2)
        self.assertIsNone(self.session.observer_identity)
        self.assertNotIn("different-private-token", error.exception.public_message)

    async def test_failed_live_token_check_cannot_use_cached_identity(self):
        from app.models import SubmissionStatus
        self.sessions.api_request = AsyncMock(side_effect=self.observer_api())
        await self.sessions.profile(self.session, include_equipment=False)
        self.sessions.api_request.side_effect = None
        self.sessions.api_request.return_value = self.response({}, 403)
        with self.assertRaises(SubmissionError) as error:
            await self.sessions.profile(self.session, include_equipment=False)
        self.assertEqual(error.exception.status, SubmissionStatus.INTERACTION_REQUIRED)
        self.assertEqual(self.code_reads(), 1)
        self.assertIsNone(self.session.observer_identity)

    async def test_another_browser_cannot_reuse_an_existing_observer_cache(self):
        self.sessions.api_request = AsyncMock(side_effect=self.observer_api())
        await self.sessions.profile(self.session, include_equipment=False)
        other = ConnectedBrowser("other-browser", uuid4(), MagicMock(), self.page, None)
        await self.sessions.profile(other, include_equipment=False)
        self.assertEqual(self.code_reads(), 2)

    async def test_reauthentication_checks_observer_again_even_if_the_api_token_is_unchanged(self):
        self.session.expected_code = "RVBA"
        api = self.observer_api()
        self.sessions.api_request = AsyncMock(side_effect=api)
        await self.sessions.profile(self.session, include_equipment=False)
        async def expired(session, url, **kwargs):
            self.sessions.api_request.side_effect = api
            return self.response({}, 403)
        self.sessions.api_request.side_effect = expired
        self.sessions.persist = AsyncMock()
        with patch("app.credentials.load", return_value={"observer_code": "RVBA", "username": "user@example.com", "password": "private-password"}), patch("app.browser.authenticate", new_callable=AsyncMock) as login:
            profile = await self.sessions.submission_profile(self.session)
        self.assertEqual(profile["observerCode"], "RVBA")
        self.assertEqual(self.code_reads(), 2)
        login.assert_awaited_once()
        self.sessions.persist.assert_awaited_once_with(self.session, profile)

    async def test_a_restored_session_keeps_its_observer_code_but_still_checks_the_live_token(self):
        import tempfile, os
        self.sessions.api_request = AsyncMock(side_effect=self.observer_api())
        await self.sessions.profile(self.session, include_equipment=False)
        self.session.context.storage_state = AsyncMock(return_value={"cookies": [], "origins": []})
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"EXORELAY_AAVSO_SESSION_ROOT": root}), \
                patch("app.credentials.save_device") as device:
            self.session.token = "t" * 48
            await self.sessions.persist(self.session, {"observerCode": "RVBA"})
            saved = (__import__("pathlib").Path(root) / f"{self.session.token}.json").read_text()
            self.assertNotIn("private-api-token", saved)
            (owner, cookies, lookup), _ = device.call_args
            self.assertEqual((device.call_count, owner, cookies), (1, self.session.owner_id, {"cookies": [], "origins": []}))
            self.assertEqual((lookup["code"], lookup["payload"]), ("RVBA", {"obscode": "RVBA"}))
            self.assertNotIn("private-api-token", str(lookup))
            restored_page = MagicMock()
            restored_page.goto, restored_page.wait_for_url = AsyncMock(), AsyncMock()
            restored_page.url = self.page.url
            self.sessions.create = AsyncMock(return_value=ConnectedBrowser(self.session.token, self.session.owner_id, MagicMock(), restored_page, "RVBA"))
            restored, _ = await self.sessions.restore(self.session.token, self.session.owner_id)
        self.assertEqual(restored.observer_identity.code, "RVBA")
        self.sessions.api_request.reset_mock()
        await self.sessions.profile(restored, include_equipment=False)
        self.assertEqual(self.code_reads(), 0)
        self.assertEqual([call.args[1].endswith("/token/") for call in self.sessions.api_request.await_args_list], [True])
        # A different live token is a different login: the code is read again.
        self.sessions.api_request.side_effect = self.observer_api("another-private-token")
        await self.sessions.profile(restored, include_equipment=False)
        self.assertEqual(self.code_reads(), 1)


class RecentCheckTests(unittest.IsolatedAsyncioTestCase):
    setUp, response, observer_api = PortalSessionTests.setUp, PortalSessionTests.response, PortalSessionTests.observer_api

    async def test_a_queue_checks_the_account_once_and_a_later_submission_checks_again(self):
        from app.browser import REUSE_SECONDS
        self.sessions.api_request = AsyncMock(side_effect=self.observer_api())
        self.assertIsNone(self.sessions.recent_profile(self.session))
        verified = await self.sessions.profile(self.session, include_equipment=False)
        requests = self.sessions.api_request.await_count
        self.assertIs(self.sessions.recent_profile(self.session), verified)
        self.assertIs(await self.sessions.submission_profile(self.session, reuse=True), verified)
        self.assertEqual((self.sessions.api_request.await_count, self.page.goto.await_count), (requests, 1))
        # Without `reuse`, as for a withdrawal, the live account is always checked.
        await self.sessions.submission_profile(self.session)
        self.assertEqual(self.sessions.api_request.await_count, requests + 1)
        later = __import__("time").monotonic() + REUSE_SECONDS + 1
        with patch("app.browser.time.monotonic", return_value=later):
            self.assertIsNone(self.sessions.recent_profile(self.session))
            await self.sessions.submission_profile(self.session, reuse=True)
        self.assertEqual(self.sessions.api_request.await_count, requests + 2)

    async def test_a_failed_account_check_or_a_changed_account_leaves_nothing_to_reuse(self):
        self.sessions.api_request = AsyncMock(side_effect=self.observer_api())
        await self.sessions.profile(self.session, include_equipment=False)
        self.session.observer_code = "OTHER"
        self.assertIsNone(self.sessions.recent_profile(self.session))
        self.session.observer_code = "RVBA"
        self.assertIsNotNone(self.sessions.recent_profile(self.session))
        self.sessions.api_request = AsyncMock(return_value=self.response({}, status=401))
        with self.assertRaises(SubmissionError):
            await self.sessions.profile(self.session, include_equipment=False)
        self.assertIsNone(self.sessions.recent_profile(self.session))

    async def test_a_verified_setup_stands_for_the_same_browser_and_exact_setup_only(self):
        from app.browser import REUSE_SECONDS
        other = ConnectedBrowser("other", uuid4(), MagicMock(), MagicMock(), "RVBA")
        self.sessions.remember_setup(self.session, "cecilia", {"siteId": "42"})
        self.assertEqual(self.sessions.recent_setup(self.session, "cecilia"), {"siteId": "42"})
        self.assertIsNone(self.sessions.recent_setup(self.session, "donald"))
        self.assertIsNone(self.sessions.recent_setup(other, "cecilia"))
        with patch("app.browser.time.monotonic", return_value=__import__("time").monotonic() + REUSE_SECONDS + 1):
            self.assertIsNone(self.sessions.recent_setup(self.session, "cecilia"))
        for index in range(40):
            self.sessions.remember_setup(self.session, f"setup-{index}", {})
        self.assertEqual(len(self.sessions.checks[self.session.token].setups), 32)
        self.sessions.forget_checks(self.session)
        self.assertIsNone(self.sessions.recent_setup(self.session, "setup-39"))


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


class ExositeRenewalTests(unittest.IsolatedAsyncioTestCase):
    async def test_clean_login_drops_stale_cookies_and_copies_only_a_verified_upload_session(self):
        sessions = BrowserSessions()
        page, original = MagicMock(), MagicMock()
        page.locator.return_value.wait_for = AsyncMock()
        original.locator.return_value.wait_for = AsyncMock()
        fresh = MagicMock(new_page=AsyncMock(return_value=page), cookies=AsyncMock(return_value=[{'name':'app1_session','value':'renewed'}]), close=AsyncMock(), add_cookies=AsyncMock())
        sessions.browser = MagicMock(version='test', new_context=AsyncMock(return_value=fresh))
        context = MagicMock(cookies=AsyncMock(return_value=[{'name':'auth0','domain':'auth.aavso.org','value':'stale'}]), add_cookies=AsyncMock())
        previous = MagicMock()
        session = ConnectedBrowser('test',uuid4(),context,original,'TEST',verification=previous)
        login = {'username':'observer','password':'private'}
        with patch('app.browser.restrict_browser_network',new_callable=AsyncMock), patch('app.browser.goto_aavso',new_callable=AsyncMock), patch('app.browser.finish_exosite_sign_in',new_callable=AsyncMock) as authenticate, patch('app.browser.VerificationGate'):
            await sessions.renew_exosite_login(session,login)
        fresh.add_cookies.assert_not_awaited()
        authenticate.assert_awaited_once_with(page,login)
        page.locator.return_value.wait_for.assert_awaited_once()
        context.add_cookies.assert_awaited_once_with([{'name':'app1_session','value':'renewed'}])
        self.assertIs(session.verification,previous)
        fresh.close.assert_awaited_once()

    async def test_failed_clean_login_never_changes_existing_cookies_and_closes_temporary_context(self):
        from app.models import SubmissionStatus
        sessions=BrowserSessions()
        page,original=MagicMock(),MagicMock()
        fresh=MagicMock(new_page=AsyncMock(return_value=page),close=AsyncMock())
        sessions.browser=MagicMock(version='test',new_context=AsyncMock(return_value=fresh))
        context=MagicMock(add_cookies=AsyncMock())
        session=ConnectedBrowser('test',uuid4(),context,original,'TEST')
        error=SubmissionError(SubmissionStatus.INTERACTION_REQUIRED,'Sign in again')
        with patch('app.browser.restrict_browser_network',new_callable=AsyncMock), patch('app.browser.goto_aavso',new_callable=AsyncMock), patch('app.browser.finish_exosite_sign_in',new=AsyncMock(side_effect=error)), patch('app.browser.VerificationGate'):
            with self.assertRaises(SubmissionError):
                await sessions.renew_exosite_login(session,{'username':'observer','password':'private'})
        context.add_cookies.assert_not_awaited()
        self.assertIsNone(session.verification)
        fresh.close.assert_awaited_once()
