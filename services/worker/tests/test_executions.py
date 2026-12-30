import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

from app.executions import JobExecutions, ReductionCancelled, check_cancelled


class JobExecutionTests(unittest.TestCase):
    def test_noirlab_jobs_leave_general_imports_free_and_keep_account_limit(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"EXOPLANET_WORLD_WORK_ROOT": tmp}):
            from app import main, noirlab_transfers
            from app.store import JobStore
            release = Event()
            executions = JobExecutions(main.executor)
            pool = noirlab_transfers.PublicTransfers()
            item = {"id": "file", "role": "science", "bytes_expected": 3}
            manifest = {"provider": "noirlab", "id": "run", "files": [item]}

            def hold(started, cancelled):
                started.set()
                release.wait(5)

            with patch.object(main, "store", JobStore()), patch.object(main, "executions", executions), \
                    patch.object(noirlab_transfers, "transfers", pool), \
                    patch.object(noirlab_transfers, "available_memory", return_value=8 * 1024**3):
                try:
                    for job in ("one", "two", "three"):
                        folder = Path(tmp) / job
                        folder.mkdir()
                        (folder / "noirlab-source.json").write_text("{}")
                        started = Event()
                        main.submit_job(job, hold, started, executor=main.import_executor, owner=job,
                                        manifest=manifest if job == "three" else None)
                        if job != "three":
                            self.assertTrue(started.wait(2))
                    self.assertFalse(started.is_set())
                    self.assertEqual(executions.count(executor=main.noirlab_executor), 3)
                    self.assertEqual(executions.count(executor=main.import_executor), 0)
                    with self.assertRaises(main.HTTPException) as error:
                        main.require_download_turn("one")
                    self.assertEqual(error.exception.status_code, 409)
                    main.require_download_turn("four")
                    other = Event()
                    main.submit_job("other", hold, other, executor=main.import_executor, owner="four")
                    self.assertTrue(other.wait(2))
                    with self.assertRaises(main.HTTPException):
                        main.require_download_turn("four")
                    pool.offer("one", "run", item, b"abc")
                    self.assertEqual(pool.used, 3)
                    self.assertTrue(executions.cancel("three"))
                    self.assertEqual(pool.used, 0)
                    self.assertFalse(pool.pending)
                    self.assertFalse(started.is_set())
                finally:
                    release.set()
                    for job in ("one", "two", "three", "other"):
                        executions.cancel(job)

    def test_executor_counts_keep_imports_separate_from_server_reductions(self):
        def operation(request, cancelled):
            cancelled.wait(3)
        with ThreadPoolExecutor(max_workers=1) as reductions, ThreadPoolExecutor(max_workers=1) as imports:
            executions = JobExecutions(reductions)
            try:
                executions.submit("import", operation, None, executor=imports)
                self.assertEqual(executions.count(), 1)
                self.assertEqual(executions.count(executor=reductions), 0)
                executions.submit("reduction", operation, None)
                self.assertEqual(executions.count(), 2)
                self.assertEqual(executions.count(executor=reductions), 1)
                self.assertTrue(executions.cancel("reduction"))
                self.assertEqual(executions.count(executor=reductions), 0)
                self.assertEqual(executions.count(executor=imports), 1)
            finally:
                executions.cancel("import")
                executions.cancel("reduction")

    def test_counts_by_owner_leave_other_accounts_out(self):
        def operation(request, cancelled):
            cancelled.wait(3)
        with ThreadPoolExecutor(max_workers=2) as imports:
            executions = JobExecutions(imports)
            try:
                executions.submit("a1", operation, None, owner="account-a")
                executions.submit("b1", operation, None, owner="account-b")
                executions.submit("none", operation, None)
                self.assertEqual(executions.count(owner="account-a"), 1)
                self.assertEqual(executions.count(owner="account-b"), 1)
                self.assertEqual(executions.count(), 3)
                self.assertTrue(executions.cancel("a1"))
                self.assertEqual(executions.count(owner="account-a"), 0)
            finally:
                for job in ("a1", "b1", "none"):
                    executions.cancel(job)

    def test_pre_cancelled_work_does_not_continue(self):
        cancelled = Event()
        cancelled.set()
        with self.assertRaises(ReductionCancelled):
            check_cancelled(cancelled)

    def test_queued_cancellation_never_invokes_the_operation(self):
        release = Event()
        invoked = Event()
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(release.wait)
            executions = JobExecutions(executor)
            try:
                executions.submit("queued", lambda request, cancelled: invoked.set(), None)
                self.assertTrue(executions.cancel("queued"))
                self.assertFalse(executions.active("queued"))
            finally:
                release.set()
        self.assertFalse(invoked.is_set())

    def test_running_cancellation_waits_for_the_operation_to_stop(self):
        started = Event()
        stopped = Event()
        def operation(request, cancelled):
            started.set()
            cancelled.wait(3)
            stopped.set()
            check_cancelled(cancelled)
        with ThreadPoolExecutor(max_workers=1) as executor:
            executions = JobExecutions(executor)
            executions.submit("running", operation, None)
            self.assertTrue(started.wait(1))
            self.assertTrue(executions.cancel("running"))
            self.assertTrue(stopped.is_set())
            self.assertFalse(executions.active("running"))

    def test_stopping_one_job_does_not_cancel_another(self):
        first = Event()
        second = Event()
        started = Event()
        def operation(request, cancelled):
            request.set()
            started.set()
            cancelled.wait(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            executions = JobExecutions(executor)
            executions.submit("first", operation, first)
            executions.submit("second", operation, second)
            self.assertTrue(first.wait(1))
            self.assertTrue(second.wait(1))
            self.assertTrue(executions.cancel("first"))
            self.assertTrue(executions.active("second"))
            executions.cancel("second")


if __name__ == "__main__":
    unittest.main()
