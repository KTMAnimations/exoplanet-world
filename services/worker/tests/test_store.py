import os
import json
import tempfile
import unittest
import sqlite3
from pathlib import Path
from unittest.mock import patch

from app.models import JobState, ReductionStatus
from app.store import JobStore


class JobStoreConnectionTests(unittest.TestCase):
    def test_connections_close_after_committing_and_rolling_back(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            store = JobStore()
            with store._connect() as committed:
                committed.execute("INSERT INTO jobs(job_id,state,progress,message) VALUES ('kept','ready',18,'Ready')")
            self.assertEqual(store.get("kept").state, JobState.READY)
            with self.assertRaises(sqlite3.ProgrammingError):
                committed.execute("SELECT 1")
            with self.assertRaisesRegex(ValueError, "fixture"):
                with store._connect() as rolled_back:
                    rolled_back.execute("INSERT INTO jobs(job_id,state,progress,message) VALUES ('discarded','ready',18,'Ready')")
                    raise ValueError("fixture")
            self.assertIsNone(store.get("discarded"))
            with self.assertRaises(sqlite3.ProgrammingError):
                rolled_back.execute("SELECT 1")


class JobStoreProgressTests(unittest.TestCase):
    def test_old_fit_log_cannot_advance_inspection_or_science_preparation(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            store = JobStore()
            for percent in (3, 16, 18, 19):
                job = f"inspection-{percent}"
                store.create(ReductionStatus(job_id=job, state=JobState.RUNNING,
                    progress=percent, message="Checking originals 20 of 1689"))
                root = Path(directory) / job
                root.mkdir()
                (root / "exotic.log").write_text("Finding transformation 2 of 1689\nFitting a Light Curve Model\n")
                current = store.get(job)
                self.assertEqual(current.progress, percent)
                self.assertEqual(current.message, "Checking originals 20 of 1689")

    def test_startup_counts_and_named_stages_update_then_yield_to_frame_progress(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            store = JobStore()
            store.create(ReductionStatus(job_id="startup", state=JobState.RUNNING, progress=20, message="Loading"))
            root = Path(directory) / "startup"
            root.mkdir()
            log = root / "exotic.log"
            for count in [0, 20, 40]:
                log.write_text(f"Starting Reduction Process\nEXORELAY_STAGE: 26\tChecking EXOTIC FITS {count} of 80\n")
                current = store.get("startup")
                self.assertEqual(current.message, f"Checking EXOTIC FITS {count} of 80")
            log.write_text("EXORELAY_STAGE: 29\tChecking WCS and comparison stars\nFinding transformation 1 of 80\n")
            self.assertEqual(store.get("startup").message, "Registering frame 1 of 80")
            store.update("startup", progress=90, message="Posterior fit")
            self.assertEqual(store.get("startup").message, "Posterior fit")

    def test_worker_startup_message_yields_to_the_next_frame_and_later_fit(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            store = JobStore()
            store.create(ReductionStatus(job_id="workers", state=JobState.RUNNING, progress=20, message="Loading"))
            root = Path(directory) / "workers"
            root.mkdir()
            log = root / "exotic.log"
            message = "Starting parallel photometry with the shared scientific engine"
            prefix = f"Finding transformation 1 of 80\nEXOPLANET_WORLD_STAGE: 30\t{message}\n"
            log.write_text(prefix)
            status = store.get("workers")
            self.assertEqual(status.message, message)
            self.assertGreaterEqual(status.progress, 30)
            self.assertEqual(store.get("workers").message, message)
            log.write_text(prefix + "Finding transformation 2 of 80\n")
            self.assertEqual(store.get("workers").message, "Registering frame 2 of 80")
            store.update("workers", progress=90, message="Posterior fit")
            log.write_text(prefix)
            self.assertEqual(store.get("workers").message, "Posterior fit")
            store.cancel("workers")
            self.assertNotEqual(store.get("workers").message, message)

    def test_candidate_counts_update_within_the_same_overall_percent_and_yield_to_posterior(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            store = JobStore()
            store.create(ReductionStatus(job_id="candidates", state=JobState.RUNNING, progress=75, message="Running"))
            root = Path(directory) / "candidates"
            root.mkdir()
            log = root / "exotic.log"
            log.write_text("Computing best comparison star\nThe Residual Standard Deviation is: 1%")
            status = root / "photometry-progress.json"
            def write(done, total=1523):
                status.write_text(json.dumps({"version": 1, "completed": done, "total": total}))
            write(1)
            first = store.get("candidates")
            write(2)
            second = store.get("candidates")
            self.assertEqual(first.progress, second.progress)
            self.assertEqual(second.message, "Testing photometry · 2 of 1523 combinations")
            write(1523)
            self.assertEqual(store.get("candidates").progress, 83)
            log.write_text("Fitting a Light Curve Model to Your Data\n[ultranest] running 12%")
            posterior = store.get("candidates")
            self.assertEqual(posterior.message, "EXOTIC posterior fit · current pass 12%")
            log.write_text("Later posterior output")
            self.assertEqual(store.get("candidates").message, posterior.message)

    def test_invalid_progress_is_ignored_and_retry_archives_old_candidate_counts(self):
        from app.runner import archive_reduction_log
        from app.exotic_fit_progress import read_progress
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            status = root / "photometry-progress.json"
            for value in [{"version": 1, "completed": 5, "total": 4},
                          {"version": 1, "completed": True, "total": 4}, {"version": 1, "completed": 0, "total": 0}]:
                status.write_text(json.dumps(value))
                self.assertIsNone(read_progress(root))
            status.write_text('{partial')
            self.assertIsNone(read_progress(root))
            status.write_text(json.dumps({"version": 1, "completed": 2, "total": 4}))
            archive_reduction_log(root)
            self.assertIsNone(read_progress(root))
            self.assertEqual(len(list((root / "previous-attempts").glob("*/photometry-progress.json"))), 1)

    def test_an_old_registration_log_does_not_replace_a_later_fit_status(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            store = JobStore()
            store.create(ReductionStatus(job_id="late-fit", state=JobState.RUNNING, progress=90, message="Fitting"))
            root = Path(directory) / "late-fit"
            root.mkdir()
            (root / "exotic.log").write_text("Pixel-aligning frame 40 of 200")
            status = store.get("late-fit")
            self.assertEqual(status.progress, 90)
            self.assertEqual(status.message, "Fitting")

    def test_registration_message_updates_even_when_integer_percentage_is_unchanged(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            store = JobStore()
            store.create(ReductionStatus(job_id="alignment", state=JobState.RUNNING, progress=20, message="EXOTIC"))
            root = Path(directory) / "alignment"
            root.mkdir()
            log = root / "exotic.log"
            log.write_text("Pixel-aligning images 40 of 200")
            first = store.get("alignment")
            log.write_text("Pixel-aligning images 41 of 200")
            second = store.get("alignment")
            self.assertEqual(first.progress, second.progress)
            self.assertEqual(second.message, "Registering frame 41 of 200")

    def test_cancelled_status_cannot_be_overwritten_by_a_late_callback(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            store = JobStore()
            store.create(ReductionStatus(job_id="cancel-test", state=JobState.RUNNING, progress=30, message="Running"))
            self.assertEqual(store.cancel("cancel-test").state, JobState.CANCELLED)
            late = store.update("cancel-test", state=JobState.SUCCEEDED, progress=100, message="Done", error="late error")
            self.assertEqual(late.state, JobState.CANCELLED)
            self.assertEqual(late.progress, 30)
            self.assertIsNone(late.error)
            self.assertEqual(JobStore().get("cancel-test").state, JobState.CANCELLED)

    def test_cancellation_does_not_change_a_completed_reduction(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            store = JobStore()
            store.create(ReductionStatus(job_id="complete-test", state=JobState.SUCCEEDED, progress=100, message="Done"))
            self.assertEqual(store.cancel("complete-test").state, JobState.SUCCEEDED)

    def test_inferred_exotic_progress_is_saved_and_never_moves_backward(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"EXORELAY_WORK_ROOT": directory}
        ):
            store = JobStore()
            store.create(
                ReductionStatus(
                    job_id="progress-test",
                    state=JobState.RUNNING,
                    progress=20,
                    message="Running EXOTIC",
                )
            )
            job_path = Path(directory) / "progress-test"
            job_path.mkdir()
            log_path = job_path / "exotic.log"
            log_path.write_text("Finding transformation 40 of 55\n", encoding="utf-8")

            inferred = store.get("progress-test")
            self.assertIsNotNone(inferred)
            self.assertGreater(inferred.progress, 20)

            log_path.write_text("EXOTIC is still working\n", encoding="utf-8")
            persisted = store.get("progress-test")
            self.assertEqual(persisted.progress, inferred.progress)

            updated = store.update(
                "progress-test", progress=20, message="Retrying an EXOTIC download"
            )
            self.assertEqual(updated.progress, inferred.progress)
            self.assertEqual(updated.message, "Retrying an EXOTIC download")

    def test_queued_transition_can_reset_progress_for_a_retry(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"EXORELAY_WORK_ROOT": directory}
        ):
            store = JobStore()
            store.create(
                ReductionStatus(
                    job_id="retry-test",
                    state=JobState.FAILED,
                    progress=80,
                    message="Failed",
                )
            )

            retried = store.update(
                "retry-test",
                state=JobState.QUEUED,
                progress=0,
                message="Queued again",
            )

            self.assertEqual(retried.progress, 0)


if __name__ == "__main__":
    unittest.main()


class JobStoreQualityBackfillTests(unittest.TestCase):
    def test_a_saved_result_gains_prior_limits_once_and_keeps_its_other_quality(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            store = JobStore()
            saved = {"radius_ratio": 0.0984, "radius_ratio_uncertainty": 0.0076, "comparison_star": "#3"}
            with store._connect() as connection:
                connection.execute("INSERT INTO jobs(job_id,state,progress,message,quality) VALUES ('fit','succeeded',100,'EXOTIC completed',?)",
                                   (json.dumps(saved),))
            output = Path(directory) / "fit" / "output"
            output.mkdir(parents=True)
            results = {"Tc": {"value": "2461155.984", "uncertainty": "0.038"}, "Rp/R*": {"value": "0.0984", "uncertainty": "0.0076"}}
            priors = {"Rp/R*": {"value": "0.0808", "uncertainty": "0.0011"}}
            (output / "AAVSO_fit.txt").write_text(f"#PRIORS-XC={json.dumps(priors)}\n#RESULTS-XC={json.dumps(results)}\n")
            quality = store.get("fit").quality
            self.assertEqual(quality.comparison_star, "#3")
            self.assertEqual([item.parameter for item in quality.prior_limits], ["rprs"])
            with store._connect() as connection:
                stored = json.loads(connection.execute("SELECT quality FROM jobs WHERE job_id = 'fit'").fetchone()[0])
            [limit] = stored["prior_limits"]
            self.assertEqual(limit["parameter"], "rprs")
            self.assertAlmostEqual(limit["limit"], 0.101)
            self.assertEqual(stored["radius_ratio"], 0.0984)
