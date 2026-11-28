import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from pydantic import ValidationError

from app import main
from app.automation import AAVSO_DELETE_URL, AAVSO_SUBMIT_URL, SubmissionError, delete_record
from app.models import SubmissionStatus

RECORD = "https://apps.aavso.org/exosite/g/20243"


class WithdrawalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.request = main.WithdrawalRequest(job_id=uuid4(), owner_id=uuid4(), browser_session="s" * 64,
            observer_code="REAL", record=20243, report_path="output/report.txt")
        output = self.root / str(self.request.job_id) / "output"
        output.mkdir(parents=True)
        (output / "report.txt").write_text("#OBSCODE=REAL\n")
        self.session = MagicMock(owner_id=self.request.owner_id)
        self.session.lock = main.asyncio.Lock()
        self.found = [RECORD, None]          # Before the delete, then after it.
        self.matches, self.code, self.deleted = True, "REAL", []

        async def find(*_args, **_kwargs):
            return self.found.pop(0) if len(self.found) > 1 else self.found[0]

        async def delete(_page, record, **_kwargs):
            self.deleted.append(record)

        for target, value in (
            ("app.main.find_matching_record", find), ("app.main.downloaded_match", AsyncMock(side_effect=lambda *_: self.matches)),
            ("app.automation.delete_record", delete), ("app.credentials.load", lambda _owner: None),
            ("app.main.asyncio.sleep", AsyncMock()), ("app.session_storage.root", lambda: self.root / "sessions"),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        sessions = MagicMock()
        sessions.restore = AsyncMock(return_value=(self.session, None))
        sessions.submission_profile = AsyncMock(side_effect=lambda _session: {"observerCode": self.code})
        patcher = patch("app.main.browser_sessions", sessions)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)

    async def withdraw(self):
        return await main.withdraw_submission(self.request, None)

    async def test_the_matching_record_is_deleted_and_confirmed_gone(self):
        result = await self.withdraw()
        self.assertEqual((result.status, self.deleted), ("withdrawn", [20243]))
        self.assertFalse(main.submission_lock.locked())

    async def test_nothing_is_deleted_unless_this_record_holds_this_report(self):
        self.found = [None]
        self.assertEqual(((await self.withdraw()).status, self.deleted), ("missing", []))
        self.found, self.matches = [RECORD, None], False
        self.assertEqual(((await self.withdraw()).status, self.deleted), ("mismatch", []))
        self.found, self.matches, self.code = [RECORD, None], True, "OTHER"
        self.assertEqual(((await self.withdraw()).status, self.deleted), ("reconnect", []))

    async def test_a_record_aavso_still_lists_is_reported_as_not_deleted(self):
        self.found = [RECORD]
        result = await self.withdraw()
        self.assertEqual((result.status, self.deleted), ("failed", [20243]))

    async def test_another_record_with_the_same_report_does_not_hide_the_deletion(self):
        self.found = [RECORD, "https://apps.aavso.org/exosite/g/20250"]
        self.assertEqual((await self.withdraw()).status, "withdrawn")

    async def test_a_search_that_fails_after_the_delete_is_unconfirmed(self):
        calls = []

        async def find(*_args, **_kwargs):
            calls.append(1)
            if len(calls) > 1:
                raise SubmissionError(SubmissionStatus.UNCERTAIN, "AAVSO's search did not finish.")
            return RECORD

        with patch("app.main.find_matching_record", find):
            result = await self.withdraw()
        self.assertEqual((result.status, self.deleted), ("unconfirmed", [20243]))

    async def test_a_running_submission_makes_the_withdrawal_wait_then_report_busy(self):
        await main.submission_lock.acquire()
        self.addCleanup(main.submission_lock.release)

        @asynccontextmanager
        async def expired(_seconds):
            raise TimeoutError
            yield

        with patch("app.main.asyncio.timeout", expired):
            self.assertEqual(((await self.withdraw()).status, self.deleted), ("busy", []))

    def test_the_request_accepts_only_a_contained_report_and_a_record_number(self):
        values = self.request.model_dump()
        for change in ({"report_path": "../report.txt"}, {"report_path": "/etc/passwd"}, {"report_path": "output/plot.png"},
                       {"record": 0}, {"record": "20243/../1"}, {"browser_session": "short"}, {"extra": 1}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                main.WithdrawalRequest(**{**values, **change})


class DeleteRecordTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_delete_link_is_followed_only_after_sign_in(self):
        page = MagicMock()
        page.url = AAVSO_SUBMIT_URL
        page.goto = AsyncMock()
        links = MagicMock()
        links.count = AsyncMock(return_value=0)
        page.locator.return_value = links
        with patch("app.verification.verify_if_needed", AsyncMock(return_value=False)):
            await delete_record(page, 20243)
            self.assertEqual([call.args[0] for call in page.goto.await_args_list], [AAVSO_SUBMIT_URL, AAVSO_DELETE_URL.format(20243)])
            page.goto.reset_mock()
            links.count = AsyncMock(return_value=1)   # Still signed out after renewing the login.
            with self.assertRaises(SubmissionError) as raised:
                await delete_record(page, 20243, renew_login=AsyncMock())
        self.assertEqual(raised.exception.status, SubmissionStatus.INTERACTION_REQUIRED)
        self.assertEqual([call.args[0] for call in page.goto.await_args_list], [AAVSO_SUBMIT_URL])


if __name__ == "__main__":
    unittest.main()
