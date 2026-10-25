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
        nav.__aenter__ = AsyncMock()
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
            with (patch.dict("os.environ", {"EXORELAY_WORK_ROOT": directory}),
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
        self.environment = patch.dict('os.environ', {'EXORELAY_AAVSO_SESSION_ROOT': str(Path(self.directory.name) / 'sessions')})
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
        async def form(_page, _request, _report, _images, progress, **kwargs):
            progress(88, 'Waiting for AAVSO receipt')
            entered.set()
            await release.wait()
            return SubmissionResponse(status=SubmissionStatus.SUBMITTED, message='Accepted', receipt_url=receipt)
        with (
            patch('app.main.submission_package', return_value=(Path('report.txt'), [])),
            patch.object(self.main.browser_sessions, 'restore', new=AsyncMock(return_value=(session, None))),
            patch.object(self.main.browser_sessions, 'submission_profile', new=AsyncMock(return_value={'observerCode': 'REAL'})),
            patch('app.main.find_matching_record', new=AsyncMock(side_effect=[None, receipt])),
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
        session = MagicMock(lock=asyncio.Lock(), verification=None)
        with patch('app.main.submission_package', return_value=(Path('report.txt'), [])), patch.object(self.main.browser_sessions, 'restore', new=AsyncMock(return_value=(session, None))), patch('app.main.find_matching_record', new=AsyncMock(return_value='https://apps.aavso.org/exosite/g/18650')), patch('app.main.submit_form', new=AsyncMock()) as form:
            response = await self.main.submit(self.req)
            self.assertEqual(response.status, SubmissionStatus.SUBMITTED)
            form.assert_not_awaited()

    async def test_progress_uses_one_scale_through_account_renewal_upload_and_confirmation(self):
        from app.models import SubmissionResponse
        session = MagicMock(lock=asyncio.Lock(), verification=None)
        receipt = 'https://apps.aavso.org/exosite/g/18650'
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
            return SubmissionResponse(status=SubmissionStatus.SUBMITTED, message='Form receipt found', receipt_url=receipt)
        async def find_record(_page, _report, _observer, progress):
            progress(92, 'Checking exact report')
            return receipt if form_mock.await_count else None
        with (
            patch('app.main.submission_package', return_value=(Path('report.txt'), [Path('plot.png')])),
            patch.object(self.main.browser_sessions, 'restore', new=AsyncMock(return_value=(session, None))),
            patch.object(self.main.browser_sessions, 'submission_profile', side_effect=profile),
            patch('app.main.setup_for_job', return_value={}),
            patch('app.main.ensure_observing_setup', new=AsyncMock(return_value={'siteId': '42', 'equipmentId': '84', 'equipmentName': 'Cecilia'})) as prepare,
            patch('app.main.submit_form', side_effect=form) as form_mock,
            patch('app.main.find_matching_record', side_effect=find_record),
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
