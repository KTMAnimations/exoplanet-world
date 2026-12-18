import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.models import JobState, ReductionStatus
from app.store import JobStore

JOB = "00000000-0000-4000-8000-000000000000"


class DeleteWhileBusyTest(unittest.TestCase):
    def test_a_deletion_that_cannot_start_promptly_is_refused_and_removes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": tmp}):
            from app import main
            store = JobStore()
            store.create(ReductionStatus(job_id=JOB, state=JobState.SUCCEEDED, progress=100, message="Done"))
            folder = Path(tmp) / JOB / "output"
            folder.mkdir(parents=True)
            (folder / "FinalLightCurve.png").write_bytes(b"plot")
            with patch.object(main, "store", store), patch.object(main, "DELETE_WAITS", (0.05, 0.05)):
                # The site gives up on a deletion that waits too long, so the worker must not carry it out afterwards.
                for busy in (main.job_lock, main.preview_lock):
                    with busy, self.assertRaises(main.HTTPException) as refused:
                        main.delete_upload(JOB, None)
                    self.assertEqual((refused.exception.status_code, refused.exception.detail), (503, main.DELETE_BUSY))
                    self.assertTrue((folder / "FinalLightCurve.png").is_file())
                    self.assertIsNotNone(store.get(JOB))
                    self.assertFalse(main.job_lock.locked() or main.preview_lock.locked(), "A refusal leaves no lock held")
                main.delete_upload(JOB, None)
                self.assertFalse((Path(tmp) / JOB).exists())
                self.assertIsNone(store.get(JOB))
                self.assertFalse(main.job_lock.locked() or main.preview_lock.locked())
                main.delete_upload(JOB, None)  # Asking again for something already gone is not an error.


if __name__ == "__main__":
    unittest.main()
