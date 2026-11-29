import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from app.executions import JobExecutions
from app.models import JobState, ObservationMetadata, ReductionStatus, ReductionRequest
from app.store import JobStore


class QueueAdmissionTests(unittest.TestCase):
    def test_memory_failures_keep_diagnostics_and_leave_originals_retryable(self):
        from app import main
        for operation in (main._run_job, main._inspect_job):
            with self.subTest(operation=operation.__name__), tempfile.TemporaryDirectory() as directory, \
                    patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": directory, "EXORELAY_WORK_ROOT": directory}):
                store = JobStore()
                job = str(uuid4())
                root = Path(directory) / job
                root.mkdir()
                original = root / "input.zip"
                original.write_bytes(b"original observation")
                store.create(ReductionStatus(job_id=job, state=JobState.QUEUED, progress=1, message="Queued"))
                request = ReductionRequest(job_id=job, archive_path=f"{job}/input.zip")
                with patch.object(main, "store", store), \
                        patch.object(main, "import_archive"), patch.object(main, "import_lco"), \
                        patch.object(main, "run_reduction", side_effect=MemoryError()), \
                        patch.object(main, "inspect_observation", side_effect=MemoryError()), \
                        self.assertLogs("app.main", level="ERROR") as logs:
                    operation(request, Event())
                self.assertEqual(store.get(job).state, JobState.FAILED)
                self.assertIn("MemoryError", store.get(job).error)
                self.assertIn("MemoryError", " ".join(logs.output))
                self.assertEqual(original.read_bytes(), b"original observation")


if __name__ == "__main__":
    unittest.main()
