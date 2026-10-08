import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from app.models import JobState, ReductionStatus
from app.store import JobStore


class UploadRemovalTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {"EXORELAY_WORK_ROOT": self.directory.name})
        self.environment.start()
        from app import main
        self.main = main
        self.store = JobStore()
        self.store_patch = patch.object(main, "store", self.store)
        self.store_patch.start()
        self.job_id = uuid4()
        self.job_path = Path(self.directory.name) / str(self.job_id)
        self.job_path.mkdir()

    def tearDown(self):
        self.store_patch.stop()
        self.environment.stop()
        self.directory.cleanup()

    def test_stop_and_edit_preserves_upload_and_returns_ready(self):
        saved = self.job_path / "observation-review.json"
        saved.write_text("{}")
        self.store.create(ReductionStatus(job_id=str(self.job_id), state=JobState.RUNNING, progress=70, message="Running"))
        with patch.object(self.main.executions, "cancel", return_value=True), patch.object(self.main.executions, "active", return_value=False):
            result = self.main.stop_and_edit_job(self.job_id, None)
        self.assertEqual(result.state, JobState.READY)
        self.assertEqual(result.progress, 19)
        self.assertTrue(saved.exists())

    def test_stop_and_edit_does_not_unlock_while_execution_is_stopping(self):
        self.store.create(ReductionStatus(job_id=str(self.job_id), state=JobState.RUNNING, progress=70, message="Running"))
        with patch.object(self.main.executions, "cancel", return_value=False):
            with self.assertRaises(HTTPException):
                self.main.stop_and_edit_job(self.job_id, None)
        self.assertEqual(self.store.get(str(self.job_id)).state, JobState.CANCELLED)

    def test_removes_only_the_requested_prestart_upload(self):
        other = Path(self.directory.name) / str(uuid4())
        other.mkdir()
        self.store.create(ReductionStatus(job_id=str(self.job_id), state=JobState.READY, progress=18, message="Ready"))
        self.main.delete_upload(self.job_id, None)
        self.assertFalse(self.job_path.exists())
        self.assertIsNone(self.store.get(str(self.job_id)))
        self.assertTrue(other.exists())

    def test_removes_completed_results_and_preserves_other_runs(self):
        other = Path(self.directory.name) / str(uuid4())
        other.mkdir()
        (self.job_path / "exotic.log").write_text("Completed")
        output = self.job_path / "output"
        output.mkdir()
        (output / "submission.zip").write_bytes(b"results")
        self.store.create(ReductionStatus(job_id=str(self.job_id), state=JobState.SUCCEEDED, progress=100, message="Done"))
        self.main.delete_upload(self.job_id, None)
        self.assertFalse(self.job_path.exists())
        self.assertIsNone(self.store.get(str(self.job_id)))
        self.assertTrue(other.exists())

    def test_active_execution_cannot_be_deleted_even_with_terminal_status(self):
        self.store.create(ReductionStatus(job_id=str(self.job_id), state=JobState.SUCCEEDED, progress=100, message="Done"))
        with patch.object(self.main.executions, "active", return_value=True):
            with self.assertRaises(HTTPException):
                self.main.delete_upload(self.job_id, None)
        self.assertTrue(self.job_path.exists())

    def test_does_not_remove_a_running_reduction(self):
        self.store.create(ReductionStatus(job_id=str(self.job_id), state=JobState.RUNNING, progress=20, message="Running"))
        with self.assertRaises(HTTPException):
            self.main.delete_upload(self.job_id, None)
        self.assertTrue(self.job_path.exists())


if __name__ == "__main__":
    unittest.main()
