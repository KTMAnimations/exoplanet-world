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

    def test_discovery_only_yields_to_native_reductions_not_imports_or_browser_aids(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            from app import main
            def operation(request, cancelled):
                cancelled.wait(3)
            with ThreadPoolExecutor(max_workers=1) as reductions, ThreadPoolExecutor(max_workers=1) as imports:
                executions = JobExecutions(reductions)
                with patch.object(main, "executions", executions), patch.object(main, "executor", reductions), \
                        patch.object(main.frame_preparation, "tasks", {Path("review"): Event()}), \
                        patch.object(main.plate_solver, "tasks", {Path("browser-solve/frame"): Event()}), \
                        patch.object(main.comparison_suggester, "tasks", {Path("suggestions"): Event()}), \
                        patch.object(main.diagnostics, "tasks", {Path("diagnostics"): Event()}):
                    try:
                        self.assertFalse(main.discovery.busy())
                        executions.submit("import", operation, None, executor=imports)
                        self.assertFalse(main.discovery.busy())
                        executions.submit("server-reduction", operation, None)
                        self.assertTrue(main.discovery.busy())
                        self.assertTrue(executions.cancel("server-reduction"))
                        self.assertFalse(main.discovery.busy())
                    finally:
                        executions.cancel("import")
                        executions.cancel("server-reduction")

    def test_uploaded_zip_and_report_inspection_and_retry_do_not_wait_for_reductions(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            from app import main
            store = JobStore()
            release_reduction = Event()
            reduction_started = Event()

            def reduce():
                reduction_started.set()
                release_reduction.wait()

            with ThreadPoolExecutor(max_workers=1) as reductions, ThreadPoolExecutor(max_workers=2) as inspections:
                reduction = reductions.submit(reduce)
                executions = JobExecutions(reductions)
                inspect_job = main._inspect_job
                try:
                    self.assertTrue(reduction_started.wait(5))
                    for extension in ("zip", "txt"):
                        for retry in (False, True):
                            with self.subTest(extension=extension, retry=retry):
                                job = str(uuid4())
                                if retry:
                                    store.create(ReductionStatus(job_id=job, state=JobState.FAILED, progress=3, message="Inspection failed"))
                                    root = Path(directory) / job
                                    root.mkdir()
                                    (root / "exotic.log").write_text("Finding transformation 2 of 1689\nOld failure")
                                completed = Event()

                                def inspect(request, cancelled):
                                    if retry:
                                        self.assertFalse((root / "exotic.log").exists())
                                        self.assertEqual(len(list((root / "previous-attempts").glob("*/exotic.log"))), 1)
                                    inspect_job(request, cancelled)
                                    completed.set()

                                metadata = ObservationMetadata(target="WASP-52 b", telescope="Test telescope",
                                    observed_at="2026-10-20", frame_count=2, initialization_path=f"{directory}/{job}/inits.json")
                                with patch.object(main, "store", store), patch.object(main, "executions", executions), \
                                        patch.object(main, "import_executor", inspections), patch.object(main, "_inspect_job", side_effect=inspect), \
                                        patch.object(main, "inspect_observation", return_value=metadata), patch.object(main, "require_capacity"):
                                    main.create_job(ReductionRequest(job_id=job, archive_path=f"{job}/input.{extension}", inspect_only=True), None)
                                    try:
                                        self.assertTrue(completed.wait(5), "Upload inspection waited for the active reduction")
                                        self.assertEqual(store.get(job).state, JobState.READY)
                                        self.assertFalse(reduction.done())
                                    finally:
                                        executions.cancel(job)
                finally:
                    release_reduction.set()

    def test_rejected_queue_admission_restores_review_or_completed_results(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT":directory}):
            from app import main
            store=JobStore()
            for original_state in [JobState.READY,JobState.SUCCEEDED]:
                job=str(uuid4())
                root=Path(directory)/job
                root.mkdir()
                original=root/'original.fits'
                original.write_bytes(b'unchanged observation')
                store.create(ReductionStatus(job_id=job,state=original_state,progress=100 if original_state==JobState.SUCCEEDED else 19,message='Original state'))
                previous=store.get(job)
                store.update(job,state=JobState.QUEUED,progress=19,message='Queued')
                with patch.object(main,'store',store),patch.object(main.executions,'submit',side_effect=RuntimeError('executor stopped')), \
                        self.assertLogs('app.main',level='ERROR'),self.assertRaises(HTTPException) as caught:
                    main.submit_job(job,lambda *_:None,None,previous=previous)
                self.assertEqual(caught.exception.status_code,503)
                self.assertEqual(store.get(job).state,original_state)
                self.assertEqual(store.get(job).message,'Original state')
                self.assertEqual(original.read_bytes(),b'unchanged observation')

    def test_rejected_new_import_leaves_a_retryable_record_instead_of_stuck_queue(self):
        with tempfile.TemporaryDirectory() as directory,patch.dict(os.environ,{'EXORELAY_WORK_ROOT':directory}):
            from app import main
            store=JobStore()
            job=str(uuid4())
            store.create(ReductionStatus(job_id=job,state=JobState.QUEUED,progress=0,message='Queued'))
            with patch.object(main,'store',store),patch.object(main.executions,'submit',side_effect=RuntimeError('executor stopped')), \
                    self.assertLogs('app.main',level='ERROR'),self.assertRaises(HTTPException) as caught:
                main.submit_job(job,lambda *_:None,None)
            self.assertEqual(caught.exception.status_code,503)
            self.assertEqual(store.get(job).state,JobState.FAILED)
            self.assertIn('Retry',store.get(job).error)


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

    def test_retry_archives_prior_log_before_exposing_running_progress(self):
        job = str(self.job_id)
        self.store.create(ReductionStatus(job_id=job, state=JobState.FAILED, progress=33, message="Failed"))
        old = "Finding transformation 34 of 566\n"
        log = self.job_path / "exotic.log"
        log.write_text(old)
        self.store.update(job, state=JobState.QUEUED, progress=19, message="Queued")
        def run(*args):
            status = self.store.get(job)
            self.assertEqual(status.state, JobState.RUNNING)
            self.assertEqual(status.message, "Preparing observation")
            self.assertEqual(status.progress, 19)
            self.assertFalse(log.exists())
            saved = list((self.job_path / "previous-attempts").glob("*/exotic.log"))
            self.assertEqual([path.read_text() for path in saved], [old])
            raise self.main.ExoticRunError("fixture stop")
        with patch.object(self.main, "run_reduction", side_effect=run):
            self.main._run_job(ReductionRequest(job_id=job, archive_path=f"{job}/input.zip"), Event())
        self.assertEqual(self.store.get(job).state, JobState.FAILED)

    def test_submitted_input_cleanup_is_deferred_while_busy_and_retried_when_idle(self):
        job = str(self.job_id)
        self.store.create(ReductionStatus(job_id=job, state=JobState.SUCCEEDED, progress=100, message="Complete"))
        dataset = self.job_path / "dataset"
        dataset.mkdir()
        original = dataset / "raw.fits"
        original.write_bytes(b"original")
        with self.main.preview_lock:
            result = self.main.expire_submitted_inputs(self.job_id, "https://apps.aavso.org/exosite/g/123", None)
            self.assertEqual(result, {"skipped": "busy"})
            self.assertTrue(original.exists())
        with patch.object(self.main.executions, "jobs", {}):
            self.assertEqual(self.main.cleanup_storage()["submitted_input_bytes"], 8)
        self.assertFalse(original.exists())
        self.assertEqual(self.store.get(job).state, JobState.SUCCEEDED)

    def test_failed_jobs_and_invalid_receipts_cannot_release_inputs(self):
        job = str(self.job_id)
        self.store.create(ReductionStatus(job_id=job, state=JobState.FAILED, progress=83, message="Failed"))
        with self.assertRaises(HTTPException) as caught:
            self.main.expire_submitted_inputs(self.job_id, "https://apps.aavso.org/exosite/g/123", None)
        self.assertEqual(caught.exception.status_code, 409)
        self.store.update(job, state=JobState.SUCCEEDED)
        with self.assertRaises(HTTPException) as caught:
            self.main.expire_submitted_inputs(self.job_id, "https://example.com/receipt", None)
        self.assertEqual(caught.exception.status_code, 422)
        self.assertFalse((self.job_path / "submitted-input-retention.json").exists())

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

class WorkerStartupTests(unittest.TestCase):
    def test_slow_discovery_recovery_does_not_block_reduction_api(self):
        from fastapi.testclient import TestClient
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'EXORELAY_WORK_ROOT': directory, 'EXOPLANET_WORLD_WORKER_TOKEN': 'test-token',
                'EXOPLANET_WORLD_LOCAL_HELPER': '0'}):
            from app import main
            scanning, release = Event(), Event()
            def slow_start():
                scanning.set()
                self.assertTrue(release.wait(5))
            with patch.object(main.discovery, 'start', side_effect=slow_start), \
                 patch.object(main.discovery, 'stop') as stopped, \
                 patch.object(main, 'cleanup_inactive_inputs', return_value={}), \
                 patch.object(main, 'cleanup_storage', return_value={}):
                with TestClient(main.app) as client:
                    try:
                        self.assertTrue(scanning.wait(2))
                        self.assertEqual(client.get('/health').status_code, 200)
                        response = client.get('/discovery/00000000-0000-4000-8000-000000000001/survey',
                                              headers={'Authorization': 'Bearer test-token'})
                        self.assertEqual(response.status_code, 503)
                        self.assertEqual(response.headers['Retry-After'], '5')
                    finally:
                        release.set()
                    self.assertTrue(main.discovery_ready.wait(2))
                stopped.assert_called_once()
                self.assertFalse(main.discovery_ready.is_set())
