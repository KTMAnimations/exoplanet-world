import asyncio
import unittest
from uuid import uuid4

from app.progress import ProgressStore


class SubmissionProgressTests(unittest.TestCase):
    def setUp(self) -> None:
        self.progress = ProgressStore()

    def tearDown(self) -> None:
        self.progress.clear()

    def test_exposes_latest_stage_without_credentials(self) -> None:
        job_id = uuid4()
        self.progress.set(job_id, 48, "Waiting for AAVSO sign-in")

        current = self.progress.get(job_id)

        self.assertIsNotNone(current)
        assert current is not None
        self.assertEqual(current.percent, 48)
        self.assertEqual(current.message, "Waiting for AAVSO sign-in")
        self.assertTrue(current.active)

    def test_completed_progress_is_never_cancellable(self) -> None:
        job_id = uuid4()
        self.progress.set(job_id, 25, "Preparing equipment", cancellable=True)
        self.assertTrue(self.progress.get(job_id).cancellable)
        self.progress.set(job_id, 100, "Finished", active=False, cancellable=True)
        self.assertFalse(self.progress.get(job_id).cancellable)


class ProgressUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_new_status_wakes_readers_for_this_job(self):
        progress = ProgressStore()
        job, other = uuid4(), uuid4()
        progress.set(job, 2, "Starting")
        revision = progress.get(job).revision
        waiting = [asyncio.create_task(progress.wait_for_change(job, revision, 30)) for _ in range(2)]
        await asyncio.sleep(0)
        progress.set(other, 100, "Complete", active=False)
        progress.set(job, 2, "Starting")
        await asyncio.sleep(0)
        self.assertFalse(any(task.done() for task in waiting))
        progress.set(job, 2, "Complete verification", interaction_required=True)
        await asyncio.wait_for(asyncio.gather(*waiting), 1)
        self.assertFalse(progress._waiting)
        newer = progress.get(job).revision
        self.assertGreater(newer, revision)
        await asyncio.wait_for(progress.wait_for_change(job, revision, 30), 1)
        progress.set(job, 100, "Confirmed", active=False)
        await asyncio.wait_for(progress.wait_for_change(job, progress.get(job).revision, 30), 1)

    async def test_timeout_and_cancellation_only_remove_their_own_reader(self):
        progress = ProgressStore()
        job = uuid4()
        progress.set(job, 25, "Reading report")
        revision = progress.get(job).revision
        reader = asyncio.create_task(progress.wait_for_change(job, revision, 30))
        await progress.wait_for_change(job, revision, 0.001)
        self.assertFalse(reader.done())
        reader.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await reader
        self.assertFalse(progress._waiting)
        self.assertEqual(progress.get(job).revision, revision)

    async def test_status_endpoint_releases_a_matching_poll_on_completion(self):
        from app import main
        job, attempt = uuid4(), uuid4()
        self.addCleanup(main.submission_progress.clear)
        main.submission_progress.set(job, 20, "Checking", attempt_id=attempt)
        first = await main.read_status(job, None)
        reader = asyncio.create_task(main.read_status(job, None, first.revision))
        await asyncio.sleep(0)
        self.assertFalse(reader.done())
        main.submission_progress.set(job, 100, "Complete", active=False, attempt_id=attempt)
        result = await asyncio.wait_for(reader, 0.3)
        self.assertEqual(result.attempt_id, attempt)
        self.assertFalse(result.active)
        self.assertGreater(result.revision, first.revision)


if __name__ == "__main__":
    unittest.main()
