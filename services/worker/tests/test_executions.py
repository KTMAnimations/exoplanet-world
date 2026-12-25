import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from app.executions import JobExecutions, ReductionCancelled, check_cancelled


class JobExecutionTests(unittest.TestCase):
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
