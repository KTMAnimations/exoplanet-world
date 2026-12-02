"""Synthetic challenges only; all external requests are intercepted."""
import asyncio
import unittest
from uuid import uuid4
from unittest.mock import patch

from fastapi.testclient import TestClient
from playwright.async_api import async_playwright

from app.automation import AAVSO_SETTINGS_URL, SubmissionError, authenticate, goto_aavso
from app.browser import ConnectedBrowser
from app.models import SubmissionStatus
from app.verification import VerificationGate, VerificationAction


class VerificationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch()
        self.context = await self.browser.new_context(viewport={"width": 1280, "height": 800})
        self.page = await self.context.new_page()
        self.submits = 0
        self.states = []
        self.gate = VerificationGate(self.page, self.states.append)
        self.owner = uuid4()
        self.token = "v" * 64
        self.session = ConnectedBrowser(self.token, self.owner, self.context, self.page, "TEST", verification=self.gate)
        await self.context.route("**/*", self.route)

    async def asyncTearDown(self):
        self.gate.close()
        await self.context.close()
        await self.browser.close()
        await self.pw.stop()

    async def route(self, route):
        if route.request.url == AAVSO_SETTINGS_URL and self.submits:
            body = '<h1>Account settings</h1><a href="/v2/accounts/settings/sites/">Sites</a>'
        elif route.request.url == AAVSO_SETTINGS_URL:
            body = '<a href="/accounts/login/">Sign in</a>'
        elif '/accounts/login/' in route.request.url:
            body = '<script>location.href="https://auth.aavso.org/u/login"</script>'
        else:
            body = '''<form onsubmit="event.preventDefault();if(document.getElementById('otp').hidden){document.getElementById('otp').hidden=false;return}fetch('/completed',{method:'POST'}).then(()=>location.href='https://apps.aavso.org/v2/accounts/settings/')">
              <input id="username"><input id="password" type="password"><input autocomplete="one-time-code" id="otp" hidden>
              <button>Continue</button></form>'''
        if route.request.url.endswith('/completed'):
            self.submits += 1
            await route.fulfill(body='ok')
            return
        await route.fulfill(content_type="text/html", body=body)

    async def paused(self, task):
        # Login crosses several browser navigations before exposing the gate.
        # Shared CI runners can take more than two seconds to complete them.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 15
        while loop.time() < deadline:
            if self.gate.active:
                return
            if task.done():
                await task
                self.fail("Work finished without a human check")
            await asyncio.sleep(.01)
        self.fail("The challenge was not exposed")

    async def test_a_new_account_step_opens_only_aavsos_emailed_link_and_lets_its_owner_use_the_page(self):
        await self.page.goto("https://auth.aavso.org/u/email-verification")
        task = asyncio.create_task(self.gate.wait(account=True))
        await self.paused(task)
        self.assertTrue(self.gate.account)
        for url in ("https://example.com/verify?ticket=1", "http://auth.aavso.org/u/email-verification?ticket=1", "https://aavso.org.example.com/x", "javascript:alert(1)"):
            with self.assertRaises(SubmissionError, msg=url):
                await self.gate.act(VerificationAction(action="open", url=url))
        await self.gate.act(VerificationAction(action="open", url="https://auth.aavso.org/u/email-verification?ticket=abc"))
        self.assertEqual(self.page.url, "https://auth.aavso.org/u/email-verification?ticket=abc")
        # AAVSO's own form has no security check on it; its owner can still type into it.
        await self.page.locator("#username").focus()
        await self.gate.act(VerificationAction(action="text", text="Jane"))
        self.assertEqual(await self.page.locator("#username").input_value(), "Jane")
        await self.gate.act(VerificationAction(action="continue"))
        await task
        self.assertFalse(self.gate.active)

    async def test_a_security_check_never_opens_a_pasted_link(self):
        task = asyncio.create_task(authenticate(self.page, "person@example.org", "secret"))
        await self.paused(task)
        self.assertFalse(self.gate.account)
        with self.assertRaises(SubmissionError):
            await self.gate.act(VerificationAction(action="open", url="https://auth.aavso.org/u/email-verification?ticket=abc"))
        self.gate.cancel()
        with self.assertRaises(SubmissionError):
            await task

    async def test_same_browser_pauses_login_until_user_completes_mfa(self):
        task = asyncio.create_task(authenticate(self.page, "person@example.org", "secret"))
        await self.paused(task)
        self.assertEqual(await self.page.locator('#username').input_value(), 'person@example.org')
        self.assertEqual(await self.page.locator('#password').input_value(), 'secret')
        self.assertFalse(task.done())
        frame = await self.gate.screenshot()
        self.assertTrue(frame.startswith(b'\xff\xd8'))
        with self.assertRaises(SubmissionError):
            await self.gate.act(VerificationAction(action="continue"))
        await self.page.locator('#otp').focus()
        await self.gate.act(VerificationAction(action="text", text="123456"))
        self.assertEqual(await self.page.locator('#otp').input_value(), "123456")
        await self.gate.act(VerificationAction(action="key", key="Enter"))
        await self.page.wait_for_url(AAVSO_SETTINGS_URL)
        # After the challenge clears, no clicking of unrelated AAVSO controls.
        with self.assertRaises(SubmissionError):
            await self.gate.act(VerificationAction(action="click", x=10, y=10))
        await self.gate.act(VerificationAction(action="continue"))
        await task
        self.assertEqual(self.states, [True, False])
        self.assertFalse(self.gate.active)

    async def test_anonymous_exosite_form_does_not_skip_normal_portal_login(self):
        requested = []
        async def portal(route):
            requested.append(route.request.url)
            if route.request.url.endswith('/exosite/submit'):
                await route.fulfill(content_type='text/html', body='<form><input id="id_report" type="file"></form>')
            elif route.request.url.startswith('https://auth.aavso.org/u/login'):
                await route.fulfill(content_type='text/html', body='''<form onsubmit="event.preventDefault();fetch('/completed',{method:'POST'}).then(()=>location.href='https://apps.aavso.org/v2/accounts/settings/')">
                  <input id="username"><input id="password" type="password"><button>Continue</button></form>''')
            else:
                await self.route(route)
        await self.context.route('**/*', portal)
        await self.context.add_cookies([{'name': 'app1_session', 'value': 'anonymous', 'url': 'https://apps.aavso.org/'}])
        await authenticate(self.page, 'person@example.org', 'synthetic-password')
        self.assertEqual(self.page.url, AAVSO_SETTINGS_URL)
        self.assertEqual(self.submits, 1)
        self.assertNotIn('https://apps.aavso.org/exosite/submit', requested)
        self.assertEqual(self.states, [])

    async def test_solved_captcha_container_can_remain_when_login_resumes(self):
        async def captcha(route):
            if route.request.url.endswith('/completed'):
                await self.route(route)
                return
            body = """<input id="username"><input id="password" type="password">
              <div data-captcha-sitekey="synthetic"><input name="captcha" type="hidden" value=""><button id="solve" onclick="document.querySelector('[name=captcha]').value='human-completed'">Complete synthetic check</button></div>
              <button id="login" onclick="fetch('/completed',{method:'POST'}).then(()=>location.href='https://apps.aavso.org/v2/accounts/settings/')">Continue</button>"""
            await route.fulfill(content_type="text/html", body=body)
        await self.page.route('https://auth.aavso.org/**', captcha)
        task = asyncio.create_task(authenticate(self.page, "person@example.org", "secret"))
        await self.paused(task)
        box = await self.page.locator('#solve').bounding_box()
        await self.gate.act(VerificationAction(action="click", x=box['x']+10, y=box['y']+10))
        await self.gate.act(VerificationAction(action="continue"))
        await task
        self.assertEqual(self.states, [True, False])

    async def test_waf_page_pauses_before_automation_continues(self):
        async def waf(route):
            await route.fulfill(status=202, content_type="text/html", body="<h1>Let's confirm you are human</h1><button onclick=\"document.body.innerHTML='<h1>Ready</h1>'\">Complete synthetic check</button>")
        await self.page.route('**/exosite/**', waf)
        task = asyncio.create_task(goto_aavso(self.page, "https://apps.aavso.org/exosite/", wait_until="domcontentloaded"))
        await self.paused(task)
        box = await self.page.get_by_role('button').bounding_box()
        await self.gate.act(VerificationAction(action="click", x=box['x']+10, y=box['y']+10))
        await self.gate.act(VerificationAction(action="continue"))
        await task
        self.assertEqual(self.states, [True, False])

    async def test_cancel_and_timeout_release_paused_work_without_resuming(self):
        await self.page.goto('https://auth.aavso.org/u/login')
        task = asyncio.create_task(self.gate.wait())
        await self.paused(task)
        await self.gate.act(VerificationAction(action="cancel"))
        with self.assertRaises(SubmissionError) as exc:
            await task
        self.assertEqual(exc.exception.status, SubmissionStatus.INTERACTION_REQUIRED)
        with patch('app.verification.HUMAN_TIMEOUT_SECONDS', .02):
            with self.assertRaises(SubmissionError):
                await self.gate.wait()
        self.assertFalse(self.gate.active)

    async def test_verification_owner_and_active_state_are_required(self):
        from app import main
        with patch.dict(main.browser_sessions.sessions, {self.token: self.session}):
            with self.assertRaises(SubmissionError):
                main.verification_for(self.token, uuid4())
            with self.assertRaises(SubmissionError):
                main.verification_for(self.token, self.owner)
            task = asyncio.create_task(self.gate.wait())
            await self.paused(task)
            self.assertIs(main.verification_for(self.token, self.owner), self.gate)
            self.gate.cancel()
            with self.assertRaises(SubmissionError):
                await task

    async def test_public_service_routes_require_private_service_authorization(self):
        from app import main
        with patch.dict('os.environ', {'EXORELAY_SUBMISSION_TOKEN': 'private-test-token'}):
            with TestClient(main.app, base_url="http://localhost") as client:
                for method in (client.get, client.post):
                    response = method(f'/connections/{self.token}/verification?owner_id={self.owner}')
                    self.assertEqual(response.status_code, 401)
