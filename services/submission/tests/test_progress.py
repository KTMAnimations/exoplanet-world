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


if __name__ == "__main__":
    unittest.main()
