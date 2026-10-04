import unittest
from uuid import uuid4

from app.main import set_progress, status, submission_progress


class SubmissionProgressTests(unittest.TestCase):
    def setUp(self) -> None:
        submission_progress.clear()

    def tearDown(self) -> None:
        submission_progress.clear()

    def test_exposes_latest_stage_without_credentials(self) -> None:
        job_id = uuid4()
        set_progress(job_id, 48, "Waiting for AAVSO sign-in")

        current = status(job_id, None)

        self.assertEqual(current.percent, 48)
        self.assertEqual(current.message, "Waiting for AAVSO sign-in")
        self.assertTrue(current.active)
        self.assertEqual(set(current.model_dump()), {"percent", "message", "active"})


if __name__ == "__main__":
    unittest.main()
