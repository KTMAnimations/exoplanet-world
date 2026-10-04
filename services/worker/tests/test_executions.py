import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from app.executions import JobExecutions, ReductionCancelled, check_cancelled


class JobExecutionTests(unittest.TestCase):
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
