import unittest
from unittest.mock import AsyncMock, MagicMock, call, patch

from app.automation import SubmissionError, authenticate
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

    async def test_an_authenticated_return_completes_login(self):
        async def return_to_apps():
            self.page.url = "https://apps.aavso.org/exosite/submit"
        self.button.click.side_effect = return_to_apps
        progress = MagicMock()
        with patch("app.automation.asyncio.sleep", new_callable=AsyncMock):
            await authenticate(self.page, "observer@example.org", "password", progress)
        progress.assert_any_call(55, "AAVSO sign-in complete")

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
                self.page.url = "https://apps.aavso.org/exosite/submit"
        with patch("app.automation.asyncio.sleep", side_effect=finish_redirect):
            await authenticate(self.page, "observer@example.org", "password", progress)
        self.assertEqual(steps, 2)
        progress.assert_any_call(55, "AAVSO sign-in complete")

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
