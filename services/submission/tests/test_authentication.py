import unittest
from unittest.mock import AsyncMock, MagicMock, call, patch

from app.automation import AAVSO_SETTINGS_URL, SubmissionError, authenticate
from app.models import SubmissionStatus


class AuthenticationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.page = MagicMock()
        self.page.url = "https://auth.aavso.org/u/login/password"
        self.page.goto = AsyncMock(return_value=MagicMock(status=200))
        self.page.wait_for_url = AsyncMock()
        self.page.wait_for_load_state = AsyncMock()
        self.controls = {}
        def locator(selector):
            if selector not in self.controls:
                control = MagicMock()
                control.first = control
                control.count = AsyncMock(return_value=0)
                control.is_visible = AsyncMock(return_value=False)
                control.wait_for = AsyncMock()
                control.fill = AsyncMock()
                control.inner_text = AsyncMock(return_value="Welcome. Email address. Password. Reset password. Continue.")
                control.all_inner_texts = AsyncMock(return_value=[])
                self.controls[selector] = control
            return self.controls[selector]
        self.page.locator.side_effect = locator
        self.page.locator('a[href$="/v2/accounts/settings/sites/"]').count.side_effect = lambda: int(self.page.url == AAVSO_SETTINGS_URL)
        self.button = MagicMock()
        self.button.click = AsyncMock()
        self.page.get_by_role.return_value = self.button

    async def test_current_unlabelled_auth0_error_is_reported_as_bad_credentials(self):
        self.page.locator("body").inner_text.return_value = "Welcome. Wrong email or password. Reset password. Continue."
        with patch("app.automation.asyncio.sleep", new_callable=AsyncMock):
            with self.assertRaises(SubmissionError) as error:
                await authenticate(self.page, "observer@example.org", "private-password")
        self.assertEqual(error.exception.status, SubmissionStatus.INVALID_CREDENTIALS)
        self.assertEqual(error.exception.public_message, "Incorrect AAVSO email or password. Check both and try again.")
        self.assertNotIn("private-password", error.exception.public_message)

    async def test_creating_an_account_fills_aavsos_sign_up_form_and_reports_its_refusals(self):
        with patch("app.automation.asyncio.sleep", new_callable=AsyncMock):
            self.page.locator("body").inner_text.return_value = "Sign up. Your password must contain: at least 8 characters. The user already exists."
            with self.assertRaises(SubmissionError) as error:
                await authenticate(self.page, "new@example.org", "private-password", create_account=True)
            self.assertEqual(error.exception.public_message, "An AAVSO account already uses this email. Sign in instead.")
            self.page.get_by_role.assert_any_call("link", name="Sign up", exact=True)
            self.page.locator("#email").fill.assert_awaited_with("new@example.org")
            self.page.locator("#username").fill.assert_not_awaited()
            self.page.locator("#password").fill.assert_awaited_with("private-password")
            # The password rules shown on every sign-up page are not a refusal; an alert is.
            self.page.url = "https://auth.aavso.org/u/signup"
            self.page.locator("body").inner_text.return_value = "Sign up. Your password must contain: at least 8 characters."
            with self.assertRaises(SubmissionError) as error:
                await authenticate(self.page, "new@example.org", "short", create_account=True)
            self.assertEqual(error.exception.status, SubmissionStatus.INTERACTION_REQUIRED)
            self.assertIn("did not accept this email or password", error.exception.public_message)
            self.page.locator("#prompt-alert, [role='alert'], .ulp-error-info.ulp-error").all_inner_texts.return_value = ["Password is too weak"]
            with self.assertRaises(SubmissionError) as error:
                await authenticate(self.page, "new@example.org", "short", create_account=True)
            self.assertEqual(error.exception.status, SubmissionStatus.INVALID_CREDENTIALS)
            self.assertNotIn("short", error.exception.public_message)

    async def test_a_new_account_that_reaches_account_settings_is_signed_in(self):
        async def return_to_apps():
            self.page.url = AAVSO_SETTINGS_URL
        clicks = []
        async def click():
            clicks.append(1)
            if len(clicks) == 2:   # The Sign up link, then Continue.
                await return_to_apps()
        self.button.click.side_effect = click
        with patch("app.automation.asyncio.sleep", new_callable=AsyncMock):
            await authenticate(self.page, "new@example.org", "password", create_account=True)
        self.assertEqual(len(clicks), 2)

    async def test_an_authenticated_return_completes_login(self):
        async def return_to_apps():
            self.page.url = AAVSO_SETTINGS_URL
        self.button.click.side_effect = return_to_apps
        progress = MagicMock()
        with patch("app.automation.asyncio.sleep", new_callable=AsyncMock) as delay:
            await authenticate(self.page, "observer@example.org", "password", progress)
        delay.assert_not_awaited()
        progress.assert_any_call(55, "AAVSO sign-in complete")

    async def test_email_prompt_is_handed_to_the_owner_without_waiting_through_redirect_grace(self):
        async def email_page():
            self.page.url = "https://auth.aavso.org/u/email-verification"
        async def finished(page):
            page.url = AAVSO_SETTINGS_URL
            return True
        self.button.click.side_effect = email_page
        self.page.locator("body").inner_text.return_value = "Verify your email address\nFollow the link in your inbox."
        with patch("app.automation.asyncio.sleep", new_callable=AsyncMock) as delay, \
                patch("app.verification.account_step", side_effect=finished) as step:
            await authenticate(self.page, "new@example.org", "password", create_account=True)
        delay.assert_awaited_once_with(0.5)
        step.assert_awaited_once_with(self.page)
        self.page.goto.assert_awaited_once()

    async def test_generic_registration_redirect_still_gets_the_full_grace_period(self):
        async def callback():
            self.page.url = "https://apps.aavso.org/accounts/auth0/login/callback/"
        self.button.click.side_effect = callback
        self.page.locator("body").inner_text.return_value = "You will need to verify your email after creating an account."
        async def finish_after_redirect(_seconds):
            if delay.await_count == 8:
                self.page.url = AAVSO_SETTINGS_URL
        with patch("app.automation.asyncio.sleep", side_effect=finish_after_redirect) as delay, \
                patch("app.verification.account_step") as step:
            await authenticate(self.page, "new@example.org", "password", create_account=True)
        self.assertEqual(delay.await_count, 8)
        step.assert_not_awaited()

    async def test_callback_url_is_not_treated_as_completed_login(self):
        async def begin_callback():
            self.page.url = "https://apps.aavso.org/accounts/auth0/login/callback/"
        self.button.click.side_effect = begin_callback
        progress = MagicMock()
        steps = 0
        async def finish_redirect(_seconds):
            nonlocal steps
            steps += 1
            if steps == 2:
                self.assertNotIn(call(55, "AAVSO sign-in complete"), progress.call_args_list)
                self.page.url = AAVSO_SETTINGS_URL
        with patch("app.automation.asyncio.sleep", side_effect=finish_redirect):
            await authenticate(self.page, "observer@example.org", "password", progress)
        self.assertEqual(steps, 2)
        progress.assert_any_call(55, "AAVSO sign-in complete")

    async def test_public_exosite_form_is_never_used_as_proof_of_login(self):
        self.page.url = "https://apps.aavso.org/exosite/submit"
        self.page.locator("#id_report").count.return_value = 1
        async def protected_portal(*args, **kwargs):
            self.page.url = "https://auth.aavso.org/u/login"
            return MagicMock(status=200)
        async def authenticated():
            self.page.url = AAVSO_SETTINGS_URL
        self.page.goto.side_effect = protected_portal
        self.button.click.side_effect = authenticated
        with patch("app.automation.asyncio.sleep", new_callable=AsyncMock):
            await authenticate(self.page, "observer@example.org", "private-password")
        self.page.goto.assert_awaited_once_with(AAVSO_SETTINGS_URL, wait_until="domcontentloaded", timeout=30_000)
        self.page.locator("#username").fill.assert_awaited_once_with("observer@example.org")
        self.page.locator("#password").fill.assert_awaited_once_with("private-password")
        self.button.click.assert_awaited_once()

    async def test_existing_portal_session_does_not_resubmit_credentials(self):
        self.page.url = AAVSO_SETTINGS_URL
        await authenticate(self.page, "observer@example.org", "private-password")
        self.page.locator("#password").fill.assert_not_awaited()
        self.button.click.assert_not_awaited()

    async def test_existing_sso_redirect_does_not_resubmit_credentials(self):
        async def sso_redirect(*args, **kwargs):
            self.page.url = AAVSO_SETTINGS_URL
        self.page.wait_for_url.side_effect = sso_redirect
        await authenticate(self.page, "observer@example.org", "private-password")
        self.page.locator("#password").fill.assert_not_awaited()
        self.button.click.assert_not_awaited()

    async def test_captcha_does_not_trigger_an_automated_bypass(self):
        self.page.locator("div[data-captcha-sitekey]").is_visible.return_value = True
        with self.assertRaises(SubmissionError) as error:
            await authenticate(self.page, "observer@example.org", "password")
        self.assertEqual(error.exception.status, SubmissionStatus.INTERACTION_REQUIRED)
        self.button.click.assert_not_awaited()

    async def test_additional_verification_is_reported(self):
        self.page.locator('input[autocomplete="one-time-code"], input[name="code"]').is_visible.return_value = True
        with patch("app.automation.asyncio.sleep", new_callable=AsyncMock):
            with self.assertRaises(SubmissionError) as error:
                await authenticate(self.page, "observer@example.org", "password")
        self.assertEqual(error.exception.status, SubmissionStatus.INTERACTION_REQUIRED)


if __name__ == "__main__":
    unittest.main()
