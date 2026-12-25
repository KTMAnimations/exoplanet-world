from __future__ import annotations

from concurrent.futures import CancelledError, Future, ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass, field
from threading import Event, RLock
from typing import Callable


class ReductionCancelled(RuntimeError):
    """The user explicitly stopped this job."""


def check_cancelled(cancelled: Event | None) -> None:
    if cancelled is not None and cancelled.is_set():
        raise ReductionCancelled("Reduction cancelled")


@dataclass
class Execution:
    cancelled: Event = field(default_factory=Event)
    future: Future | None = None
    executor: ThreadPoolExecutor | None = None
    owner: str = ""


class JobExecutions:
    def __init__(self, executor: ThreadPoolExecutor):
        self.executor = executor
        self.lock = RLock()
        self.jobs: dict[str, Execution] = {}

    def submit(self, job_id: str, operation: Callable, request, *, executor: ThreadPoolExecutor | None = None, owner: str = "") -> None:
        with self.lock:
            if self.active(job_id):
                raise ValueError("This job is still stopping. Try again shortly.")
            selected_executor = executor or self.executor
            execution = Execution(executor=selected_executor, owner=owner)
            self.jobs[job_id] = execution
            try:
                execution.future = selected_executor.submit(operation, request, execution.cancelled)
            except Exception:
                self.jobs.pop(job_id, None)
                raise
            execution.future.add_done_callback(lambda _: self._finished(job_id, execution))

    def _finished(self, job_id: str, execution: Execution) -> None:
        with self.lock:
            if self.jobs.get(job_id) is execution:
                self.jobs.pop(job_id, None)

    def active(self, job_id: str) -> bool:
        with self.lock:
            execution = self.jobs.get(job_id)
            return execution is not None and (execution.future is None or not execution.future.done())

    def count(self, *, executor: ThreadPoolExecutor | None = None, owner: str | None = None) -> int:
        with self.lock:
            return sum((executor is None or job.executor is executor) and (owner is None or job.owner == owner)
                       for job in self.jobs.values())

    def cancel(self, job_id: str, *, wait_seconds: float = 8) -> bool:
        with self.lock:
            execution = self.jobs.get(job_id)
            if execution is None:
                return True
            execution.cancelled.set()
            future = execution.future
            if future is not None:
                future.cancel()
        if future is None:
            return False
        try:
            future.result(timeout=wait_seconds)
        except TimeoutError:
            return False
        except (CancelledError, ReductionCancelled):
            pass
        except Exception:
            # The worker records execution errors separately in its job store.
            pass
        return True
