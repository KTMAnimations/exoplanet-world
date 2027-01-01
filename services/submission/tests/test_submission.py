import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from pydantic import ValidationError

from app.automation import AAVSO_EXOSITE_LOGIN_URL, AAVSO_SUBMIT_URL, SubmissionError, select_setup, submission_package, submit_form, finish_exosite_sign_in
from app.models import SubmissionRequest, SubmissionStatus


def request():
    return SubmissionRequest(job_id=uuid4(), owner_id=uuid4(), browser_session="s" * 64,
        observer_code="REAL", telescope="Cecilia", observatory="MicroObservatory",
        site_id="42", equipment_id="84", report_path="output/report.txt", image_paths=["output/plot.png"])


class PackageTests(unittest.TestCase):
    def test_observer_code_is_checked_and_path_traversal_is_blocked(self):
        req = request()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / str(req.job_id) / "output"
            output.mkdir(parents=True)
            (output / "plot.png").write_bytes(b"image")
            report = output / "report.txt"
            for text in ("#OBSCODE=OTHER\n", "#OBSCODE=REAL\n#OBSCODE=OTHER\n", "#TYPE=EXOPLANET\n"):
                report.write_text(text)
                with self.assertRaises(SubmissionError):
                    submission_package(req, root)
            report.write_text("#OBSCODE=REAL\n")
            self.assertEqual(submission_package(req, root)[0], report.resolve())
            outside = root / "outside.txt"
            outside.write_text("#OBSCODE=REAL\n")
            report.unlink()
            report.symlink_to(outside)
            with self.assertRaises(SubmissionError):
                submission_package(req, root)

    def test_direct_credentials_cannot_bypass_verified_account_setup(self):
        with self.assertRaises(ValidationError):
            SubmissionRequest(job_id=uuid4(), username="user@example.org", password="private",
                telescope="Cecilia", observatory="MicroObservatory", report_path="report.txt", image_paths=["plot.png"])
        values = request().model_dump()
        for field in ("browser_session", "owner_id", "observer_code"):
            with self.subTest(missing=field), self.assertRaises(ValidationError):
                SubmissionRequest(**{key: value for key, value in values.items() if key != field})
        with self.assertRaises(ValidationError):
            SubmissionRequest(**values, username="user@example.org", password="private")


class FormTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.req = request()
        self.page = MagicMock()
        self.page.url = "https://apps.aavso.org/exosite/submit"
        self.page.goto = AsyncMock()
        self.page.wait_for_url = AsyncMock()
        self.controls = {}
        def locator(selector):
            if selector not in self.controls:
                control = MagicMock()
                control.first = control
                control.filter.return_value = control
                control.count = AsyncMock(return_value=0)
                control.wait_for = AsyncMock()
                control.is_visible = AsyncMock(return_value=False)
                control.fill = AsyncMock()
                control.inner_text = AsyncMock(return_value="")
                control.set_input_files = AsyncMock()
                control.check = AsyncMock()
                control.all_inner_texts = AsyncMock(return_value=[])
                control.evaluate_all = AsyncMock(return_value=[])
                control.locator.side_effect = locator
                control.get_by_role.return_value.click = AsyncMock()
                self.controls[selector] = control
            return self.controls[selector]
        self.page.locator.side_effect = locator
        self.page.get_by_role.return_value.click = AsyncMock()
        nav = self.page.expect_navigation.return_value
        self.post_status = 200
        def navigation(*_args):
            response = asyncio.get_running_loop().create_future()
            response.set_result(MagicMock(status=self.post_status))
            return MagicMock(value=response)
        nav.__aenter__ = AsyncMock(side_effect=navigation)
        nav.__aexit__ = AsyncMock(return_value=False)

    async def run_form(self, receipts=(None, None)):
        with patch("app.automation.select_setup", new_callable=AsyncMock), patch("app.automation.find_receipt", new=AsyncMock(side_effect=receipts)):
            return await submit_form(self.page, self.req, Path("report.txt"), [Path("plot.png")])

    async def test_new_receipt_confirms_acceptance(self):
        result = await self.run_form((None, "https://apps.aavso.org/exosite/g/123/"))
        self.assertEqual(result.status, SubmissionStatus.SUBMITTED)

    async def test_portal_login_completes_the_separate_exosite_session_before_upload(self):
        self.page.locator('a[href^="/accounts/login/"]').count.side_effect = [1, 0]
        result = await self.run_form((None, "https://apps.aavso.org/exosite/g/123/"))
        self.assertEqual(result.status, SubmissionStatus.SUBMITTED)
        self.assertEqual([call.args[0] for call in self.page.goto.await_args_list], [AAVSO_SUBMIT_URL, AAVSO_EXOSITE_LOGIN_URL])
        self.page.wait_for_url.assert_not_awaited()

    async def test_incomplete_exosite_sign_in_never_attaches_or_submits_results(self):
        self.page.locator('a[href^="/accounts/login/"]').count.return_value = 1
        self.page.url = "https://apps.aavso.org/accounts/auth0/login/?private=callback"
        self.page.locator('form#oauth2Form[method="POST" i] button[type="submit"]').first.is_visible = AsyncMock(return_value=False)
        with patch("app.automation.asyncio.sleep", new_callable=AsyncMock), self.assertRaises(SubmissionError) as error:
            await self.run_form()
        self.assertEqual(error.exception.status, SubmissionStatus.INTERACTION_REQUIRED)
        self.assertNotIn('private callback', error.exception.public_message)
        self.page.locator('#id_report').set_input_files.assert_not_awaited()
        self.page.locator("form[enctype='multipart/form-data']").get_by_role.return_value.click.assert_not_awaited()

    async def test_exosite_sso_confirms_only_the_login_form_before_upload(self):
        self.page.url = "https://apps.aavso.org/accounts/auth0/login/?next=/exosite/submit"
        button = self.page.locator('form#oauth2Form[method="POST" i] button[type="submit"]')
        button.first.is_visible = AsyncMock(return_value=True)
        async def complete(**kwargs):
            self.page.url = AAVSO_SUBMIT_URL
        button.click = AsyncMock(side_effect=complete)
        await finish_exosite_sign_in(self.page)
        button.click.assert_awaited_once()
        self.page.locator('#id_report').set_input_files.assert_not_awaited()
        self.page.locator("form[enctype='multipart/form-data']").get_by_role.return_value.click.assert_not_awaited()

    async def test_expired_exosite_session_uses_remembered_login_before_any_upload(self):
        self.page.url = "https://auth.aavso.org/u/login?private=state"
        self.page.locator('#username').is_visible.return_value = True
        async def complete():
            self.page.url = AAVSO_SUBMIT_URL
        self.page.get_by_role.return_value.click.side_effect = complete
        await finish_exosite_sign_in(self.page, {"username": "observer", "password": "private"})
        self.page.locator('#username').fill.assert_awaited_once_with('observer')
        self.page.locator('#password').fill.assert_awaited_once_with('private')
        self.page.locator('#id_report').set_input_files.assert_not_awaited()

    async def test_expired_exosite_session_without_saved_login_requires_reconnection(self):
        self.page.url = "https://auth.aavso.org/u/login?private=state"
        self.page.locator('#username').is_visible.return_value = True
        with self.assertRaises(SubmissionError) as error:
            await finish_exosite_sign_in(self.page)
        self.assertEqual(error.exception.status, SubmissionStatus.INTERACTION_REQUIRED)
        self.page.get_by_role.return_value.click.assert_not_awaited()
        self.page.locator('#id_report').set_input_files.assert_not_awaited()

    async def test_aavso_authentication_error_stops_before_upload_without_another_login(self):
        self.page.url = "https://apps.aavso.org/v2/error/authentication/?private=state"
        with self.assertRaises(SubmissionError) as error:
            await finish_exosite_sign_in(self.page, {"username": "observer", "password": "private"})
        self.assertEqual(error.exception.status, SubmissionStatus.REJECTED)
        self.assertIn('No report was submitted',error.exception.public_message)
        self.assertNotIn('private',error.exception.public_message)
        self.page.get_by_role.return_value.click.assert_not_awaited()
        self.page.locator('#id_report').set_input_files.assert_not_awaited()

    async def test_old_receipt_and_empty_success_alert_do_not_confirm_upload(self):
        self.page.locator(".alert-success, [role='alert']").count.return_value = 1
        result = await self.run_form(("https://apps.aavso.org/exosite/g/123/",) * 2)
        self.assertEqual(result.status, SubmissionStatus.UNCERTAIN)

    async def test_visible_validation_errors_are_rejected(self):
        self.page.locator(".alert-danger, .errorlist").all_inner_texts.return_value = ["Report format invalid"]
        result = await self.run_form()
        self.assertEqual(result.status, SubmissionStatus.REJECTED)
        self.assertIn("Report format invalid", result.message)

    async def test_conflicting_receipt_and_errors_require_review(self):
        self.page.locator(".alert-danger, .errorlist").all_inner_texts.return_value = ["Error"]
        result = await self.run_form((None, "https://apps.aavso.org/exosite/g/123/"))
        self.assertEqual(result.status, SubmissionStatus.UNCERTAIN)

    async def test_positive_success_text_confirms_acceptance(self):
        self.page.locator(".alert-success, [role='alert']").all_inner_texts.return_value = ["Successfully submitted"]
        result = await self.run_form()
        self.assertEqual(result.status, SubmissionStatus.SUBMITTED)

    async def test_exosite_upload_successful_notice_confirms_acceptance(self):
        #notice wins over form text
        self.page.locator(".alert-success, [role='alert']").all_inner_texts.return_value = ["Upload Successful"]
        self.page.locator("form[enctype='multipart/form-data']").evaluate_all.return_value = ['This field is required']
        result = await self.run_form()
        self.assertEqual(result.status, SubmissionStatus.SUBMITTED)

    async def test_timeout_after_click_is_uncertain(self):
        self.page.expect_navigation.return_value.__aexit__.side_effect = PlaywrightTimeoutError("lost response")
        with self.assertRaises(SubmissionError) as error:
            await self.run_form((None,))
        self.assertEqual(error.exception.status, SubmissionStatus.UNCERTAIN)

    async def test_unexpected_redirect_after_click_is_uncertain(self):
        async def redirected(*_args):
            self.page.url = "https://unexpected.example/"
        self.page.expect_navigation.return_value.__aexit__.side_effect = redirected
        with self.assertRaises(SubmissionError) as error:
            await self.run_form((None,))
        self.assertEqual(error.exception.status, SubmissionStatus.UNCERTAIN)

    async def test_invalid_form_never_clicks_submit(self):
        self.page.locator("input:invalid,select:invalid,textarea:invalid").count.return_value = 1
        self.page.locator("input:invalid,select:invalid,textarea:invalid").evaluate_all.return_value = ["Equipment"]
        with self.assertRaises(SubmissionError) as error:
            await self.run_form((None,))
        self.assertIn("Equipment", error.exception.public_message)
        self.page.locator("form[enctype='multipart/form-data']").get_by_role.return_value.click.assert_not_awaited()

    async def test_dependent_equipment_dropdown_waits_for_verified_id(self):
        control = MagicMock()
        control.select_option = AsyncMock()
        from app.selection import SelectOption
        with patch("app.automation.read_options", new=AsyncMock(side_effect=[
            [SelectOption("1", "Previous site's equipment")], [SelectOption("84", "Cecilia")]])), patch("app.automation.asyncio.sleep", new_callable=AsyncMock):
            await select_setup(control, kind="equipment", preferred_id="84", labels=["Cecilia"])
        control.select_option.assert_awaited_once_with("84")

    async def test_a_rerendered_form_with_field_errors_is_a_rejection(self):
        self.page.locator("form[enctype='multipart/form-data']").evaluate_all.return_value = ['The exoplanet name is not in the AAVSO database.']
        result = await self.run_form()
        self.assertEqual(result.status, SubmissionStatus.REJECTED)
        self.assertIn('not in the AAVSO database', result.message)

    async def test_client_errors_are_refusals_and_server_errors_stay_uncertain(self):
        self.post_status = 413
        with patch('app.automation.save_diagnostic', new_callable=AsyncMock) as diagnostic:
            result = await self.run_form()
            self.assertEqual(result.status, SubmissionStatus.REJECTED)
            self.assertIn('HTTP 413', result.message)
            self.assertIn('No report was submitted', result.message)
            self.post_status = 500
            result = await self.run_form()
        self.assertEqual(result.status, SubmissionStatus.UNCERTAIN)
        self.assertIn('HTTP 500', result.message)
        self.assertEqual(diagnostic.await_count, 2)

    async def test_field_errors_never_override_a_success_or_new_receipt(self):
        self.page.locator("form[enctype='multipart/form-data']").evaluate_all.return_value = ['Required']
        result = await self.run_form((None, 'https://apps.aavso.org/exosite/g/123/'))
        self.assertEqual(result.status, SubmissionStatus.SUBMITTED)
        self.page.url = 'https://apps.aavso.org/exosite/'
        result = await self.run_form()
        self.assertEqual(result.status, SubmissionStatus.UNCERTAIN, 'Field text away from the form is not a rejection')

    async def test_an_unclear_response_reports_what_aavso_showed(self):
        self.page.url = 'https://apps.aavso.org/exosite/'
        self.page.locator(".alert, .messages, [role='alert'], h1, h2").all_inner_texts.return_value = ['Exoplanet Database Search', '  Upload\nqueued  ']
        result = await self.run_form()
        self.assertEqual(result.status, SubmissionStatus.UNCERTAIN)
        self.assertIn('HTTP 200, page /exosite/', result.message)
        self.assertIn('Exoplanet Database Search Upload queued', result.message)


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_lco_passband_mismatch_stops_before_account_setup_or_upload(self):
        from app import main
        from test_lco_setup import metadata
        req = request()
        session = MagicMock(lock=asyncio.Lock())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / str(req.job_id)
            root.mkdir()
            (root / "observing-setup.json").write_text(json.dumps(metadata()))
            report = root / "report.txt"
            report.write_text('#FILTER-XC={"fwhm":[{"value":589,"units":"nm"},{"value":589.3,"units":"nm"}]}\n')
            with (patch.dict("os.environ", {"EXOPLANET_WORLD_WORK_ROOT": directory}),
                  patch("app.main.find_matching_record", new=AsyncMock(return_value=None)),
                  patch("app.main.submission_package", return_value=(report, [])),
                  patch.object(main.browser_sessions, "restore", new=AsyncMock(return_value=(session, None))),
                  patch.object(main.browser_sessions, "submission_profile", new_callable=AsyncMock) as profile,
                  patch("app.main.ensure_observing_setup", new_callable=AsyncMock) as setup,
                  patch("app.main.submit_form", new_callable=AsyncMock) as upload):
                result = await main.submit(req)
            self.assertEqual(result.status, SubmissionStatus.SETUP_MISMATCH)
            self.assertIn("586", result.message)
            profile.assert_not_awaited()
            setup.assert_not_awaited()
            upload.assert_not_awaited()

    async def test_preparation_timeout_is_retryable_but_post_click_timeout_is_uncertain(self):
        from app import main
        req = request()
        session = MagicMock(lock=asyncio.Lock())
        for clicked in (False, True):
            async def profile(*_args, **kwargs):
                kwargs["progress"](72, "Reading your observer code")
                if not clicked:
                    raise TimeoutError()
                return {"observerCode": "REAL"}
            async def form(_page, _request, _report, _images, progress, **kwargs):
                progress(88, "Waiting for receipt")
                raise TimeoutError()
            with (
                patch("app.main.find_matching_record", new=AsyncMock(return_value=None)),
                patch("app.main.submission_package", return_value=(Path("report.txt"), [Path("plot.png")])),
                patch("app.main.setup_for_job", return_value={}),
                patch.object(main.browser_sessions, "restore", new=AsyncMock(return_value=(session, None))),
                patch.object(main.browser_sessions, "submission_profile", side_effect=profile),
                patch("app.main.ensure_observing_setup", new=AsyncMock(return_value={"siteId": "42", "equipmentId": "84", "equipmentName": "Cecilia"})),
                patch("app.main.submit_form", side_effect=form),
            ):
                result = await main.submit(req)
            self.assertEqual(result.status, SubmissionStatus.UNCERTAIN if clicked else SubmissionStatus.SETUP_MISMATCH)


if __name__ == "__main__":
    unittest.main()


class BackgroundSubmissionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app import main
        self.main = main
        self.old_tasks = main.submission_tasks
        self.old_requests = main.submission_requests
        self.old_cancellations = main.submission_cancellations
        main.submission_tasks = {}
        main.submission_requests = {}
        main.submission_cancellations = set()
        self.req = request()
        self.req.attempt_id = uuid4()
        self.directory = tempfile.TemporaryDirectory()
        self.environment = patch.dict('os.environ', {'EXOPLANET_WORLD_AAVSO_SESSION_ROOT': str(Path(self.directory.name) / 'sessions')})
        self.environment.start()
        self.main.submission_progress.clear()

    async def asyncTearDown(self):
        for task in self.main.submission_tasks.values():
            task.cancel()
        await asyncio.gather(*self.main.submission_tasks.values(), return_exceptions=True)
        self.main.submission_tasks = self.old_tasks
        self.main.submission_requests = self.old_requests
        self.main.submission_cancellations = self.old_cancellations
        self.main.submission_progress.clear()
        self.environment.stop()
        self.directory.cleanup()

    async def test_background_work_is_idempotent_and_outcome_survives_memory_loss(self):
        from app.models import SubmissionResponse
        release = asyncio.Event()
        async def result(*_args):
            await release.wait()
            return SubmissionResponse(status=SubmissionStatus.SUBMITTED, message='Exact report found', receipt_url='https://apps.aavso.org/exosite/g/18650')
        with patch('app.main.submission_package'), patch.object(self.main.browser_sessions, 'restore', new=AsyncMock()), patch('app.main.submit', new=AsyncMock(side_effect=result)) as submit:
            self.assertEqual(await self.main.start_submission(self.req, None), {'accepted': True})
            self.assertEqual(await self.main.start_submission(self.req, None), {'accepted': True})
            await asyncio.sleep(0)
            self.assertEqual(submit.await_count, 1)
            self.assertTrue(self.main.submission_progress.get(self.req.job_id).active)
            release.set()
            await self.main.submission_tasks[str(self.req.job_id)]
        self.main.submission_progress.clear()
        progress = self.main.submission_progress.get(self.req.job_id)
        self.assertEqual(progress.attempt_id, self.req.attempt_id)
        self.assertEqual(progress.result.status, SubmissionStatus.SUBMITTED)
        self.assertFalse(progress.active)
        outcome = Path(self.directory.name) / 'submission-outcomes' / f'{self.req.job_id}.json'
        self.assertEqual(outcome.stat().st_mode & 0o777, 0o600)
        self.assertNotIn('password', outcome.read_text())

    def cancellation(self, **values):
        return self.main.SubmissionCancel(owner_id=values.get('owner_id', self.req.owner_id),
            attempt_id=values.get('attempt_id', self.req.attempt_id))

    async def test_stalled_browser_startup_is_acknowledged_once_and_can_be_cancelled(self):
        opening = asyncio.Event()
        async def stalled(*_args):
            opening.set()
            await asyncio.Event().wait()
        with patch("app.main.submission_package", return_value=(Path("report"), [])) as package, \
                patch("app.main.accepted_report", return_value=Path("report")), \
                patch.object(self.main.browser_sessions, "restore", side_effect=stalled) as restore, \
                patch("app.main.submit_form", new=AsyncMock()) as upload:
            self.assertEqual(await asyncio.wait_for(self.main.start_submission(self.req, None), 1), {"accepted": True})
            await asyncio.wait_for(opening.wait(), 1)
            self.assertFalse(self.main.submission_lock.locked())
            self.assertTrue(self.main.submission_progress.get(self.req.job_id).cancellable)
            self.assertEqual(await self.main.start_submission(self.req, None), {"accepted": True})
            cancelled = await asyncio.wait_for(self.main.cancel_submission(self.req.job_id, self.cancellation(), None), 1)
            self.assertEqual(cancelled.result.status, SubmissionStatus.CANCELLED)
            restore.assert_awaited_once()
            package.assert_called_once()
            upload.assert_not_awaited()

    async def test_cancel_queued_attempt_before_its_coroutine_starts(self):
        with patch('app.main.submission_package'), patch.object(self.main.browser_sessions, 'restore', new=AsyncMock()), patch('app.main.submit', new=AsyncMock()) as submit:
            await self.main.start_submission(self.req, None)
            progress = await self.main.cancel_submission(self.req.job_id, self.cancellation(), None)
        submit.assert_not_awaited()
        self.assertFalse(progress.active)
        self.assertFalse(progress.cancellable)
        self.assertEqual(progress.result.status, SubmissionStatus.CANCELLED)
        self.main.submission_progress.clear()
        self.assertEqual(self.main.submission_progress.get(self.req.job_id).result.status, SubmissionStatus.CANCELLED)

    async def test_cancel_during_equipment_preparation_never_sends_report_and_releases_locks(self):
        entered = asyncio.Event()
        async def prepare(*_args):
            entered.set()
            await asyncio.Event().wait()
        session = MagicMock(lock=asyncio.Lock(), verification=None)
        with (
            patch('app.main.submission_package', return_value=(Path('report.txt'), [])),
            patch.object(self.main.browser_sessions, 'restore', new=AsyncMock(return_value=(session, None))),
            patch.object(self.main.browser_sessions, 'submission_profile', new=AsyncMock(return_value={'observerCode': 'REAL'})),
            patch('app.main.find_matching_record', new=AsyncMock(return_value=None)),
            patch('app.main.setup_for_job', return_value={}),
            patch('app.main.ensure_observing_setup', side_effect=prepare),
            patch('app.main.submit_form', new=AsyncMock()) as form,
        ):
            await self.main.start_submission(self.req, None)
            await asyncio.wait_for(entered.wait(), 2)
            self.assertEqual(self.main.submission_progress.get(self.req.job_id).percent, 25)
            self.assertTrue(self.main.submission_progress.get(self.req.job_id).cancellable)
            progress = await self.main.cancel_submission(self.req.job_id, self.cancellation(), None)
        form.assert_not_awaited()
        self.assertEqual(progress.result.status, SubmissionStatus.CANCELLED)
        self.assertFalse(session.lock.locked())
        self.assertFalse(self.main.submission_lock.locked())

    async def test_cancel_cannot_interrupt_final_click_or_replace_accepted_receipt(self):
        from app.models import SubmissionResponse
        from fastapi import HTTPException
        entered, release = asyncio.Event(), asyncio.Event()
        session = MagicMock(lock=asyncio.Lock(), verification=None)
        receipt = 'https://apps.aavso.org/exosite/g/18650'
        report = Path(self.directory.name) / 'report.txt'
        report.write_text('#OBSCODE=REAL\n')
        async def form(_page, _request, _report, _images, progress, **kwargs):
            progress(88, 'Waiting for AAVSO receipt')
            entered.set()
            await release.wait()
            return SubmissionResponse(status=SubmissionStatus.SUBMITTED, message='Accepted', receipt_url=receipt)
        with (
            patch('app.main.submission_package', return_value=(report, [])),
            patch.object(self.main.browser_sessions, 'restore', new=AsyncMock(return_value=(session, None))),
            patch.object(self.main.browser_sessions, 'submission_profile', new=AsyncMock(return_value={'observerCode': 'REAL'})),
            patch('app.main.find_matching_record', new=AsyncMock(side_effect=[None, receipt])),
            patch('app.main.downloaded_match', new=AsyncMock(return_value=True)),
            patch('app.main.setup_for_job', return_value={}),
            patch('app.main.ensure_observing_setup', new=AsyncMock(return_value={'siteId': '42', 'equipmentId': '84', 'equipmentName': 'Cecilia'})),
            patch('app.main.submit_form', side_effect=form),
        ):
            await self.main.start_submission(self.req, None)
            await asyncio.wait_for(entered.wait(), 2)
            self.assertFalse(self.main.submission_progress.get(self.req.job_id).cancellable)
            with self.assertRaises(HTTPException) as error:
                await self.main.cancel_submission(self.req.job_id, self.cancellation(), None)
            self.assertEqual(error.exception.status_code, 409)
            release.set()
            await self.main.submission_tasks[str(self.req.job_id)]
            completed = await self.main.cancel_submission(self.req.job_id, self.cancellation(), None)
        self.assertEqual(completed.result.status, SubmissionStatus.SUBMITTED)
        self.assertEqual(completed.result.receipt_url, receipt)

    async def test_wrong_owner_and_stale_attempt_cannot_cancel_current_work(self):
        from fastapi import HTTPException
        from app.models import SubmissionResponse
        entered, release = asyncio.Event(), asyncio.Event()
        async def submit(_request):
            entered.set()
            await release.wait()
            return SubmissionResponse(status=SubmissionStatus.UNCERTAIN, message='Check AAVSO')
        with patch('app.main.submission_package'), patch.object(self.main.browser_sessions, 'restore', new=AsyncMock()), patch('app.main.submit', side_effect=submit):
            await self.main.start_submission(self.req, None)
            await entered.wait()
            for values, code in [({'owner_id': uuid4()}, 403), ({'attempt_id': uuid4()}, 409)]:
                with self.assertRaises(HTTPException) as error:
                    await self.main.cancel_submission(self.req.job_id, self.cancellation(**values), None)
                self.assertEqual(error.exception.status_code, code)
                self.assertFalse(self.main.submission_tasks[str(self.req.job_id)].done())
            release.set()
            await self.main.submission_tasks[str(self.req.job_id)]

    async def test_cancelling_a_waiting_attempt_does_not_release_another_submissions_slot(self):
        slot = asyncio.Semaphore(0)
        with patch('app.main.submission_package'), patch.object(self.main.browser_sessions, 'restore', new=AsyncMock()), patch('app.main.submission_lock', slot):
            await self.main.start_submission(self.req, None)
            await asyncio.sleep(0)
            progress = await self.main.cancel_submission(self.req.job_id, self.cancellation(), None)
            self.assertEqual(progress.result.status, SubmissionStatus.CANCELLED)
            self.assertTrue(slot.locked())

    async def test_shutdown_cancellation_never_claims_operator_cancelled_the_upload(self):
        entered = asyncio.Event()
        async def submit(_request):
            entered.set()
            await asyncio.Event().wait()
        with patch('app.main.submission_package'), patch.object(self.main.browser_sessions, 'restore', new=AsyncMock()), patch('app.main.submit', side_effect=submit):
            await self.main.start_submission(self.req, None)
            await entered.wait()
            task = self.main.submission_tasks[str(self.req.job_id)]
            task.cancel()
            await task
        self.assertEqual(self.main.submission_progress.get(self.req.job_id).result.status, SubmissionStatus.UNCERTAIN)

    async def test_verification_only_does_not_touch_setup_or_submit_form(self):
        self.req.verify_only = True
        session = MagicMock(lock=asyncio.Lock(), verification=None)
        with patch('app.main.submission_package', return_value=(Path('report.txt'), [])), patch.object(self.main.browser_sessions, 'restore', new=AsyncMock(return_value=(session, None))), patch('app.main.find_matching_record', new=AsyncMock(return_value=None)), patch('app.main.setup_for_job') as setup, patch('app.main.submit_form', new=AsyncMock()) as form:
            response = await self.main.submit(self.req)
            self.assertEqual(response.status, SubmissionStatus.UNCERTAIN)
            setup.assert_not_called()
            form.assert_not_awaited()

    async def test_existing_exact_report_prevents_duplicate_upload(self):
        self.req.prior_reports = {"18650": uuid4()}
        session = MagicMock(lock=asyncio.Lock(), verification=None)
        with patch('app.main.submission_package', return_value=(Path('report.txt'), [])), patch.object(self.main.browser_sessions, 'restore', new=AsyncMock(return_value=(session, None))), patch('app.main.find_matching_record', new=AsyncMock(return_value='https://apps.aavso.org/exosite/g/18650')), patch('app.main.submit_form', new=AsyncMock()) as form:
            response = await self.main.submit(self.req)
            self.assertEqual(response.status, SubmissionStatus.SUBMITTED)
            form.assert_not_awaited()

    async def test_different_reduction_of_live_profile_stops_before_upload(self):
        prior = uuid4()
        self.req.prior_reports = {"22477": prior}
        session = MagicMock(lock=asyncio.Lock(), verification=None)
        profile = {"instrument": "noirlab", "site_name": "SOAR", "equipment_name": "SOI Cousins I"}

        async def lookup(page, report, observer, progress, checked):
            checked.add("22477")
            return None

        with (patch("app.main.submission_package", return_value=(Path("report.txt"), [])),
              patch.object(self.main.browser_sessions, "restore", new=AsyncMock(return_value=(session, None))),
              patch("app.main.find_matching_record", new=lookup),
              patch("app.main.setup_for_job", return_value=profile) as setup,
              patch("app.main.submit_form", new=AsyncMock()) as form):
            response = await self.main.submit(self.req)
            self.assertEqual(response.status, SubmissionStatus.REJECTED)
            self.assertIn("#22477", response.message)
            self.assertIn("Nothing was uploaded", response.message)
            self.assertEqual([call.args[1] for call in setup.call_args_list], [self.req.job_id, prior])
            form.assert_not_awaited()

    def test_profile_conflict_requires_live_receipt_and_matching_setup(self):
        self.req.prior_reports = {"22321": uuid4()}
        current = {"instrument": "noirlab", "site_name": "CTIO", "equipment_name": "Tek2K Cousins R"}
        with patch("app.main.setup_for_job", return_value=current) as prior:
            def conflict(checked):
                return self.main.conflicting_record(self.req, checked, Path(self.directory.name), current)
            self.assertIsNone(conflict({"22477"}))
            prior.assert_not_called()
            self.assertEqual(conflict({"22321"}), "22321")
            for key in current:
                prior.return_value = {**current, key: "different"}
                self.assertIsNone(conflict({"22321"}))
            prior.side_effect = FileNotFoundError()
            self.assertIsNone(conflict({"22321"}))

    async def test_progress_uses_one_scale_through_account_renewal_upload_and_confirmation(self):
        from app.models import SubmissionResponse
        session = MagicMock(lock=asyncio.Lock(), verification=None)
        receipt = 'https://apps.aavso.org/exosite/g/18650'
        report = Path(self.directory.name) / 'report.txt'
        report.write_text('#OBSCODE=REAL\n')
        pause = 'Reading your observer code in 2s (AAVSO requires a pause between requests)'
        async def profile(_session, *, progress):
            for percent, message in [(65, 'Opening account'), (68, 'Confirming account'), (72, pause),
                                     (12, 'Renewing login'), (22, 'Opening sign-in'), (55, 'Signed in'),
                                     (65, 'Opening account'), (72, 'Reading your observer code')]:
                progress(percent, message)
            verification.call_args.args[1](True)
            verification.call_args.args[1](False)
            return {'observerCode': 'REAL'}
        async def form(_page, _request, _report, _images, progress, **kwargs):
            for percent in [60, 67, 73, 80, 88, 100]:
                progress(percent, f'Form {percent}')
            current = self.main.submission_progress.get(self.req.job_id)
            self.assertTrue(current.active)
            self.assertLess(current.percent, 100)
            self.assertFalse(self.main.status(self.req.job_id, None).upload_acknowledged)
            return SubmissionResponse(status=SubmissionStatus.SUBMITTED, message='Form receipt found', receipt_url=receipt)
        async def find_record(_page, _report, _observer, progress, checked):
            if form_mock.await_count:
                self.assertIn("previous-record", checked)
            else:
                checked.add("previous-record")
            progress(92, 'Checking exact report')
            status = self.main.status(self.req.job_id, None)
            self.assertEqual(status.upload_acknowledged, bool(form_mock.await_count))
            self.assertIsNone(status.result)
            return receipt if form_mock.await_count else None
        with (
            patch('app.main.submission_package', return_value=(report, [Path('plot.png')])),
            patch.object(self.main.browser_sessions, 'restore', new=AsyncMock(return_value=(session, None))),
            patch.object(self.main.browser_sessions, 'submission_profile', side_effect=profile),
            patch('app.main.setup_for_job', return_value={}),
            patch('app.main.ensure_observing_setup', new=AsyncMock(return_value={'siteId': '42', 'equipmentId': '84', 'equipmentName': 'Cecilia'})) as prepare,
            patch('app.main.submit_form', side_effect=form) as form_mock,
            patch('app.main.find_matching_record', side_effect=find_record),
            patch('app.main.downloaded_match', new=AsyncMock(return_value=False)),
            patch('app.main.VerificationGate') as verification,
            patch.object(self.main.submission_progress, 'set', wraps=self.main.submission_progress.set) as updates,
        ):
            response = await self.main.submit(self.req)
        prepare.assert_awaited_once()
        self.assertEqual(response.status, SubmissionStatus.SUBMITTED)
        self.assertEqual(response.receipt_url, receipt)
        states = [(call.args[1], call.args[2], call.kwargs) for call in updates.call_args_list]
        percentages = [percent for percent, _, _ in states]
        self.assertEqual(percentages, sorted(percentages))
        self.assertLess(next(percent for percent, message, _ in states if message == pause), 25)
        self.assertTrue(any(kwargs.get('interaction_required') for _, _, kwargs in states))
        self.assertEqual(next(percent for percent, message, _ in states if message == 'Form 100'), 90)
        self.assertEqual(states[-2][0], 92)
        self.assertEqual(states[-1][0], 100)
        self.assertFalse(states[-1][2]['active'])


class SubmissionHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app import main
        self.main = main
        self.req = request()
        self.req.attempt_id = uuid4()
        self.receipt = 'https://apps.aavso.org/exosite/g/18650'
        self.session = MagicMock(lock=asyncio.Lock(), verification=None)
        self.session.page.is_closed.return_value = False
        main.submission_progress.clear()
        self.directory = tempfile.TemporaryDirectory()
        self.report = Path(self.directory.name) / 'report.txt'
        self.report.write_text('#OBSCODE=REAL\n')
        #each test has its own loop
        self.settings = [patch.object(main, 'PAGE_RETRY_SECONDS', 0), patch.object(main, 'CONFIRM_DELAYS', (0, 0, 0, 0)),
                         patch.object(main, 'submission_lock', asyncio.Semaphore(1))]
        for setting in self.settings:
            setting.start()

    async def asyncTearDown(self):
        for setting in self.settings:
            setting.stop()
        self.directory.cleanup()
        self.main.submission_progress.clear()
        self.main.submission_stages.clear()

    def flow(self, *, find=None, profile=None, form=None, downloaded=False):
        from app.models import SubmissionResponse
        async def accepted(_page, _request, _report, _images, progress, **kwargs):
            progress(88, 'Waiting for AAVSO receipt')
            return SubmissionResponse(status=SubmissionStatus.SUBMITTED, message='AAVSO accepted the submission.', receipt_url=self.receipt)
        self.find = AsyncMock(side_effect=find or [None, self.receipt])
        self.form = AsyncMock(side_effect=form or accepted)
        self.downloaded = AsyncMock(return_value=downloaded)
        return [
            patch('app.main.submission_package', return_value=(self.report, [Path('plot.png')])),
            patch.object(self.main.browser_sessions, 'restore', new=AsyncMock(return_value=(self.session, None))),
            patch.object(self.main.browser_sessions, 'submission_profile', new=AsyncMock(side_effect=profile or [{'observerCode': 'REAL'}])),
            patch('app.main.setup_for_job', return_value={}),
            patch('app.main.ensure_observing_setup', new=AsyncMock(return_value={'siteId': '42', 'equipmentId': '84', 'equipmentName': 'Cecilia'})),
            patch('app.main.find_matching_record', new=self.find),
            patch('app.main.downloaded_match', new=self.downloaded),
            patch('app.main.submit_form', new=self.form),
        ]

    async def run_flow(self, **options):
        from contextlib import ExitStack
        with ExitStack() as stack:
            for item in self.flow(**options):
                stack.enter_context(item)
            updates = stack.enter_context(patch.object(self.main.submission_progress, 'set', wraps=self.main.submission_progress.set))
            result = await self.main.submit(self.req)
        return result, [call.args[2] for call in updates.call_args_list]

    async def test_a_second_submission_waits_for_the_first_instead_of_failing(self):
        await self.main.submission_lock.acquire()
        try:
            from contextlib import ExitStack
            with ExitStack() as stack:
                for item in self.flow():
                    stack.enter_context(item)
                waiting = asyncio.create_task(self.main.submit(self.req))
                for _ in range(20):
                    await asyncio.sleep(0)
                current = self.main.submission_progress.get(self.req.job_id)
                self.assertEqual(current.message, 'Waiting for another AAVSO submission or check to finish')
                self.assertTrue(current.cancellable)
                self.form.assert_not_awaited()
                self.main.submission_lock.release()
                result = await asyncio.wait_for(waiting, 2)
        finally:
            if self.main.submission_lock.locked():
                self.main.submission_lock.release()
        self.assertEqual(result.status, SubmissionStatus.SUBMITTED)
        self.form.assert_awaited_once()
        self.assertFalse(self.main.submission_lock.locked())

    async def test_delayed_receipt_allows_another_observer_without_resending(self):
        from contextlib import ExitStack
        first = self.req
        other = request()
        other.attempt_id, other.observer_code, other.verify_only = uuid4(), "NEXT", True
        other_session = MagicMock(lock=asyncio.Lock(), verification=None)
        waiting, resume = asyncio.Event(), asyncio.Event()
        searches = []
        sleep = asyncio.sleep

        async def delay(seconds):
            waiting.set()
            await resume.wait()
            await sleep(seconds)

        async def find(page, _report, code, *_args):
            self.assertTrue(self.main.submission_lock.locked())
            searches.append(code)
            if code == "NEXT":
                self.assertIs(page, other_session.page)
                self.assertTrue(self.session.lock.locked())
                return self.receipt
            return self.receipt if searches.count("REAL") == 3 else None

        async def restore(_token, owner):
            return (self.session if owner == first.owner_id else other_session), None

        with ExitStack() as stack:
            for item in self.flow(find=find):
                stack.enter_context(item)
            stack.enter_context(patch.object(self.main.browser_sessions, "restore", side_effect=restore))
            stack.enter_context(patch.object(self.main, "CONFIRM_DELAYS", (0, 0.05)))
            stack.enter_context(patch.object(self.main.asyncio, "sleep", side_effect=delay))
            task = asyncio.create_task(self.main.submit(first))
            try:
                await asyncio.wait_for(waiting.wait(), 1)
                state = self.main.status(first.job_id, None)
                self.assertTrue(state.upload_acknowledged)
                self.assertFalse(state.cancellable)
                result = await asyncio.wait_for(self.main.submit(other), 1)
                self.assertEqual(result.status, SubmissionStatus.SUBMITTED)
                self.assertFalse(task.done())
            finally:
                resume.set()
                original = await asyncio.wait_for(task, 1)
            self.assertEqual(original.status, SubmissionStatus.SUBMITTED)
            self.form.assert_awaited_once()
            self.assertEqual(searches, ["REAL", "REAL", "NEXT", "REAL"])
            self.assertFalse(self.main.submission_lock.locked())

    async def test_a_queue_that_never_clears_reports_no_upload_and_keeps_the_other_slot(self):
        real_timeout = asyncio.timeout
        await self.main.submission_lock.acquire()
        try:
            from contextlib import ExitStack
            with ExitStack() as stack:
                for item in self.flow():
                    stack.enter_context(item)
                stack.enter_context(patch.object(self.main.asyncio, 'timeout', lambda _seconds: real_timeout(0.05)))
                result = await self.main.submit(self.req)
            self.assertTrue(self.main.submission_lock.locked(), 'The running submission keeps its slot')
        finally:
            self.main.submission_lock.release()
        self.assertEqual(result.status, SubmissionStatus.REJECTED)
        self.assertIn('No upload was submitted', result.message)
        self.form.assert_not_awaited()

    def recently_checked(self, *, account=True, setup=True):
        """browser verified account moments ago"""
        import time
        from app.browser import RecentChecks
        sessions = self.main.browser_sessions
        self.session.observer_code = 'REAL'
        self.addCleanup(sessions.forget_checks, self.session)
        if account:
            sessions.checks.setdefault(self.session.token, RecentChecks()).account = (time.monotonic(), {'observerCode': 'REAL'})
        if setup:
            sessions.remember_setup(self.session, '{}', ({'siteId': '42', 'equipmentId': '84', 'equipmentName': 'Cecilia'},
                                                         ('Verified observing site: MicroObservatory', 'Verified equipment: Cecilia')))

    async def test_a_queue_checks_the_account_and_setup_once_and_every_report_itself(self):
        from contextlib import ExitStack
        self.session.observer_code = 'REAL'
        self.addCleanup(self.main.browser_sessions.forget_checks, self.session)
        async def verify(_page, _setup, _progress, on_complete):
            on_complete('Verified observing site: MicroObservatory')
            return {'siteId': '42', 'equipmentId': '84', 'equipmentName': 'Cecilia'}
        with ExitStack() as stack:
            for item in self.flow(find=[None, self.receipt] * 3, profile=[{'observerCode': 'REAL'}] * 3):
                stack.enter_context(item)
            setup = stack.enter_context(patch('app.main.ensure_observing_setup', new=AsyncMock(side_effect=verify)))
            profile = self.main.browser_sessions.submission_profile
            self.assertEqual((await self.main.submit(self.req)).status, SubmissionStatus.SUBMITTED)
            self.assertEqual((profile.await_count, setup.await_count), (1, 1))
            #second run reads only its report
            self.recently_checked(setup=False)
            self.req.attempt_id = uuid4()
            with patch.object(self.main.submission_progress, 'set', wraps=self.main.submission_progress.set) as snapshots:
                self.assertEqual((await self.main.submit(self.req)).status, SubmissionStatus.SUBMITTED)
            self.assertEqual((profile.await_count, setup.await_count), (1, 1))
            self.assertEqual((self.find.await_count, self.form.await_count), (4, 2))
            completed = max((call.kwargs.get("completed", ()) for call in snapshots.call_args_list), key=len)
            self.assertIn('Verified observer code REAL', completed)
            self.assertEqual(completed.count('Verified observing site: MicroObservatory'), 1)
            self.assertEqual((self.form.await_args.args[1].site_id, self.form.await_args.args[1].equipment_id), ('42', '84'))
            #different setup is verified again
            stack.enter_context(patch('app.main.setup_for_job', return_value={'site_name': 'Elsewhere'}))
            self.req.attempt_id = uuid4()
            self.assertEqual((await self.main.submit(self.req)).status, SubmissionStatus.SUBMITTED)
            self.assertEqual((profile.await_count, setup.await_count), (1, 2))

    async def test_a_reused_check_aavso_no_longer_accepts_is_repeated_in_full_before_anything_is_sent(self):
        from app.models import SubmissionResponse
        for status in (SubmissionStatus.SETUP_MISMATCH, SubmissionStatus.INTERACTION_REQUIRED, SubmissionStatus.INVALID_CREDENTIALS):
            with self.subTest(status=status):
                self.main.submission_progress.clear()
                self.req.attempt_id = uuid4()
                self.recently_checked()
                calls = 0
                async def form(_page, _request, _report, _images, progress, **kwargs):
                    nonlocal calls
                    calls += 1
                    if calls == 1:
                        raise SubmissionError(status, 'Exoplanet World could not identify the matching AAVSO site.')
                    progress(88, 'Waiting for AAVSO receipt')
                    return SubmissionResponse(status=SubmissionStatus.SUBMITTED, message='AAVSO accepted the submission.', receipt_url=self.receipt)
                with patch('app.main.ensure_observing_setup', new=AsyncMock(return_value={'siteId': '43', 'equipmentId': '85', 'equipmentName': 'Cecilia'})) as setup:
                    patches = [item for index, item in enumerate(self.flow(form=form, downloaded=True)) if index != 4]
                    from contextlib import ExitStack
                    with ExitStack() as stack:
                        for item in patches:
                            stack.enter_context(item)
                        snapshots = stack.enter_context(patch.object(self.main.submission_progress, 'set', wraps=self.main.submission_progress.set))
                        result = await self.main.submit(self.req)
                        self.main.browser_sessions.submission_profile.assert_awaited_once()
                setup.assert_awaited_once()
                self.assertEqual((result.status, calls), (SubmissionStatus.SUBMITTED, 2))
                self.assertEqual(self.form.await_args.args[1].site_id, '43')
                self.assertEqual(self.find.await_count, 1, 'the duplicate check is not repeated')
                completed = max((call.kwargs.get("completed", ()) for call in snapshots.call_args_list), key=len)
                self.assertEqual(completed.count('Verified observer code REAL'), 1)

    async def test_cached_account_never_replays_an_unverified_setup_save(self):
        from contextlib import ExitStack
        from app.setup import UnverifiedSave
        self.recently_checked(setup=False)
        with ExitStack() as stack:
            for item in self.flow(find=[None]):
                stack.enter_context(item)
            setup = self.main.ensure_observing_setup
            setup.side_effect = UnverifiedSave(SubmissionStatus.SETUP_MISMATCH, "Could not verify the saved equipment.")
            result = await self.main.submit(self.req)
        self.assertEqual(result.status, SubmissionStatus.SETUP_MISMATCH)
        setup.assert_awaited_once()
        self.form.assert_not_awaited()

    async def test_only_a_refused_reuse_is_checked_again_and_never_after_the_upload_started(self):
        refused = SubmissionError(SubmissionStatus.SETUP_MISMATCH, 'Exoplanet World could not identify the matching AAVSO site.')
        #nothing reused so failure stands
        result, _ = await self.run_flow(find=[None], form=[refused])
        self.assertEqual(result.status, SubmissionStatus.SETUP_MISMATCH)
        self.form.assert_awaited_once()
        #rejection says nothing about reuse
        self.main.submission_progress.clear()
        self.req.attempt_id = uuid4()
        self.recently_checked()
        result, _ = await self.run_flow(find=[None], form=[SubmissionError(SubmissionStatus.REJECTED, 'Check AAVSO submission fields.')])
        self.assertEqual(result.status, SubmissionStatus.REJECTED)
        self.form.assert_awaited_once()
        #never resend after final click
        self.main.submission_progress.clear()
        self.req.attempt_id = uuid4()
        self.recently_checked()
        async def clicked(_page, _request, _report, _images, progress, **kwargs):
            progress(88, 'Waiting for AAVSO receipt')
            raise refused
        result, _ = await self.run_flow(find=[None, self.receipt], form=clicked)
        self.form.assert_awaited_once()
        self.assertEqual(result.status, SubmissionStatus.SUBMITTED, 'the exact report was then found at AAVSO')

    async def test_matched_records_are_offered_to_a_new_sign_in_and_saved_when_they_change(self):
        hints = {'["sites", "micro"]': ['42', True]}
        matched = {**hints, '["equipment", "42", "cecilia"]': ['84', True]}
        for after, saves in ((matched, 1), (hints, 0)):
            with self.subTest(saves=saves), patch('app.setup_hints.load', return_value=hints) as load, patch('app.setup_hints.save') as save, \
                    patch('app.main.restore_matches') as restore, patch('app.main.saved_matches', return_value=after):
                self.main.submission_progress.clear()
                self.main.browser_sessions.forget_checks(self.session)
                self.req.attempt_id = uuid4()
                result, _ = await self.run_flow()
                self.assertEqual(result.status, SubmissionStatus.SUBMITTED)
                load.assert_called_once_with(self.session.owner_id, 'REAL')
                restore.assert_called_once_with(self.session.page, hints)
                self.assertEqual(save.call_count, saves)
                if saves:
                    save.assert_called_once_with(self.session.owner_id, 'REAL', matched)

    async def test_page_failures_before_upload_retry_without_repeating_an_upload(self):
        from playwright.async_api import Error as PlaywrightError
        with patch.object(self.main.submission_progress, 'set', wraps=self.main.submission_progress.set) as snapshots:
            result, messages = await self.run_flow(find=[None, None], profile=[PlaywrightError('net::ERR_CONNECTION_RESET'), {'observerCode': 'REAL'}], downloaded=True)
        attempts = [call.kwargs["completed"] for call in snapshots.call_args_list
                    if call.args[2] == "Checking connected AAVSO session"]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(attempts[1].count("Checked AAVSO for a duplicate report"), 1)
        self.assertEqual(result.status, SubmissionStatus.SUBMITTED)
        self.assertIn("AAVSO's page did not finish loading. Retrying (2 of 3)", messages)
        self.form.assert_awaited_once()
        #page failures stop before upload
        self.main.submission_progress.clear()
        failure = PlaywrightError('net::ERR_TIMED_OUT')
        result, _ = await self.run_flow(find=[None] * 3, profile=[failure] * 3)
        self.assertEqual(result.status, SubmissionStatus.SETUP_MISMATCH)
        self.assertIn('No upload was submitted', result.message)
        self.form.assert_not_awaited()

    async def test_a_page_failure_after_the_final_click_is_never_retried(self):
        from playwright.async_api import Error as PlaywrightError
        async def lost(_page, _request, _report, _images, progress, **kwargs):
            progress(88, 'Waiting for AAVSO receipt')
            raise PlaywrightError('Target page, context or browser has been closed')
        result, _ = await self.run_flow(form=lost)
        self.assertEqual(result.status, SubmissionStatus.UNCERTAIN)
        self.form.assert_awaited_once()

    async def test_the_record_aavso_links_is_verified_directly_before_searching(self):
        result, messages = await self.run_flow(find=[None], downloaded=True)
        self.assertEqual(result.status, SubmissionStatus.SUBMITTED)
        self.assertEqual(result.receipt_url, self.receipt)
        self.assertEqual(self.downloaded.await_args.args[1], '18650')
        self.assertEqual(self.find.await_count, 1, 'Only the duplicate check searches AAVSO')
        self.assertIn('Verifying the record AAVSO created', messages)

    async def test_an_unlisted_upload_is_searched_again_before_it_is_uncertain(self):
        result, messages = await self.run_flow(find=[None, None, None, self.receipt])
        self.assertEqual(result.status, SubmissionStatus.SUBMITTED)
        self.assertIn('Checking AAVSO for the new record (check 3 of 4)', messages)
        self.main.submission_progress.clear()
        from app.models import SubmissionResponse
        async def unclear(_page, _request, _report, _images, progress, **kwargs):
            progress(88, 'Waiting for AAVSO receipt')
            return SubmissionResponse(status=SubmissionStatus.UNCERTAIN, message='AAVSO did not return a clear submission receipt (its page was /exosite/).')
        result, _ = await self.run_flow(find=[None] * 5, form=unclear)
        self.assertEqual(result.status, SubmissionStatus.UNCERTAIN)
        self.assertIn('its page was /exosite/', result.message)
        self.assertIn('has not listed a matching report yet', result.message)
        self.assertFalse(result.upload_acknowledged)
        self.assertEqual(self.form.await_count, 1)
        #acceptance not listed still blocks upload
        self.main.submission_progress.clear()
        result, _ = await self.run_flow(find=[None] * 5)
        self.assertEqual(result.status, SubmissionStatus.UNCERTAIN)
        self.assertIn('AAVSO accepted the upload', result.message)
        self.assertIn('do not upload it again', result.message)
        self.assertTrue(result.upload_acknowledged)

    async def test_waits_between_record_checks_show_a_countdown(self):
        with patch.object(self.main, 'CONFIRM_DELAYS', (0, 1.2)):
            result, messages = await self.run_flow(find=[None, None, self.receipt])
        self.assertEqual(result.status, SubmissionStatus.SUBMITTED)
        self.assertIn('AAVSO has not listed the new record yet. Checking again in 2s', messages)
        self.assertIn('AAVSO has not listed the new record yet. Checking again in 1s', messages)

    async def test_fast_empty_receipt_check_splits_first_pause_and_preserves_all_retries(self):
        from types import SimpleNamespace
        now = 0
        checks = []

        async def sleep(seconds):
            nonlocal now
            now += seconds

        async def listing(*_args):
            checks.append(now)
            return self.receipt if now >= 120 else None

        with patch.object(self.main, "time", SimpleNamespace(monotonic=lambda: now)), \
                patch.object(self.main.asyncio, "sleep", side_effect=sleep), \
                patch.object(self.main, "CONFIRM_DELAYS", (0, 20, 40, 60)), \
                patch.object(self.main, "find_matching_record", side_effect=listing):
            result = await self.main.confirm_upload(self.session.page, self.report, "REAL", None, MagicMock(),
                                                    set(), acknowledged=True)
        self.assertEqual(result, self.receipt)
        self.assertEqual(checks, [0, 4, 20, 60, 120])

    async def test_no_extra_search_after_failure_unclear_upload_slow_response_or_old_reports(self):
        from types import SimpleNamespace
        for mode in ("failed", "slow", "uncertain", "old"):
            now = 0
            checks = []

            async def advance(seconds):
                nonlocal now
                now += seconds

            async def listing(*_args):
                checks.append(now)
                if len(checks) > 1:
                    return self.receipt
                if mode == "failed":
                    raise SubmissionError(SubmissionStatus.UNCERTAIN, "Incomplete")
                if mode == "slow":
                    await advance(3)
                return None

            with self.subTest(mode=mode), patch.object(self.main, "time", SimpleNamespace(monotonic=lambda: now)), \
                    patch.object(self.main.asyncio, "sleep", side_effect=advance), \
                    patch.object(self.main, "CONFIRM_DELAYS", (0, 20, 40, 60)), \
                    patch.object(self.main, "find_matching_record", side_effect=listing):
                result = await self.main.confirm_upload(self.session.page, self.report, "REAL", None, MagicMock(),
                                                        {"42"} if mode == "old" else set(), acknowledged=mode != "uncertain")
                self.assertEqual(result, self.receipt)
                self.assertEqual(checks, [0, 23 if mode == "slow" else 20])

    async def test_search_outage_stops_before_the_form_and_never_restarts_an_upload(self):
        from app.receipts import SearchUnavailable
        result, updates = await self.run_flow(find=[SearchUnavailable()])
        self.assertEqual(result.status, SubmissionStatus.REJECTED)
        self.assertTrue(result.search_unavailable)
        self.assertIn("No report was submitted", result.message)
        self.assertEqual(updates[-1], result.message)
        self.form.assert_not_awaited()
        self.find.assert_awaited_once()

        result, _ = await self.run_flow(find=[None, SearchUnavailable()])
        self.assertEqual(result.status, SubmissionStatus.UNCERTAIN)
        self.assertTrue(result.search_unavailable)
        self.assertIn("acknowledged", result.message)
        self.assertTrue(result.upload_acknowledged)
        self.assertIn("Do not upload again", result.message)
        self.assertEqual(self.find.await_count, 2)
        self.form.assert_awaited_once()

        self.req.verify_only = True
        result, _ = await self.run_flow(find=[SearchUnavailable()])
        self.assertEqual(result.status, SubmissionStatus.UNCERTAIN)
        self.assertTrue(result.search_unavailable)
        self.form.assert_not_awaited()

    async def test_an_incomplete_duplicate_check_before_upload_is_retryable(self):
        incomplete = SubmissionError(SubmissionStatus.UNCERTAIN, "AAVSO's matching-report search did not finish.")
        result, _ = await self.run_flow(find=[incomplete])
        self.assertEqual(result.status, SubmissionStatus.REJECTED)
        self.assertIn('No report was submitted', result.message)
        self.form.assert_not_awaited()
        self.req.verify_only = True
        result, _ = await self.run_flow(find=[incomplete])
        self.assertEqual(result.status, SubmissionStatus.UNCERTAIN, 'A check that cannot finish confirms nothing')

    async def test_a_filter_label_exosite_rejects_is_uploaded_and_matched_in_the_custom_form(self):
        label = '#FILTER-XC={"name": "CBB", "desc": "Astrodon ExoPlanet-BB", "fwhm": [{"value": "500.0", "units": "nm"}, {"value": "1000.0", "units": "nm"}]}'
        self.report.write_text(f"#OBSCODE=REAL\n#NOTES=Original filter: Astrodon ExoPlanet-BB.\n#FILTER=CBB\n{label}\n2461326.3,0.98,0.004\n")
        uploaded = {}
        from app.models import SubmissionResponse
        async def accepted_form(_page, _request, report, _images, progress, **kwargs):
            uploaded["path"], uploaded["text"] = report, report.read_text()
            progress(88, 'Waiting for AAVSO receipt')
            return SubmissionResponse(status=SubmissionStatus.SUBMITTED, message='AAVSO accepted the submission.')
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {'EXOPLANET_WORLD_AAVSO_SESSION_ROOT': str(Path(directory) / 'sessions')}):
            result, _ = await self.run_flow(find=[None, self.receipt], form=accepted_form)
            self.assertEqual(result.status, SubmissionStatus.SUBMITTED)
            self.assertNotEqual(uploaded["path"], self.report)
            self.assertIn("#FILTER=N/A\n", uploaded["text"])
            self.assertIn('"name": "N/A", "desc": "Custom"', uploaded["text"])
            self.assertEqual(self.find.await_args_list[0].args[1], uploaded["path"], "The duplicate check and receipt match the uploaded bytes")
            self.assertFalse((Path(directory) / 'submission-reports').exists() and any((Path(directory) / 'submission-reports').iterdir()),
                             "The prepared copy is removed after the attempt")
        self.assertIn("#FILTER=CBB", self.report.read_text(), "EXOTIC's output is not modified")
        #accepted label uploads from report
        self.report.write_text("#OBSCODE=REAL\n#FILTER=V\n#FILTER-XC={\"name\": \"V\", \"desc\": \"Johnson V\", \"fwhm\": []}\n")
        result, _ = await self.run_flow(find=[None, self.receipt], form=accepted_form)
        self.assertEqual(uploaded["path"], self.report)

    async def test_failed_attempts_are_logged_with_their_last_step(self):
        from app.models import SubmissionResponse
        self.main.submission_stages[str(self.req.job_id)] = 'Finishing AAVSO submission sign-in'
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {'EXOPLANET_WORLD_AAVSO_SESSION_ROOT': str(Path(directory) / 'sessions')}), \
                self.assertLogs('app.main', 'WARNING') as logs:
            self.main.complete_submission(self.req, SubmissionResponse(status=SubmissionStatus.INTERACTION_REQUIRED,
                message='AAVSO did not finish submission sign-in. Reconnect AAVSO and try again.'))
        self.assertIn('Finishing AAVSO submission sign-in', logs.output[0])
        self.assertIn('interaction_required', logs.output[0])
        self.assertNotIn(str(self.req.job_id), self.main.submission_stages)

