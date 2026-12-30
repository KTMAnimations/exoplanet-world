"""bounded downloads with isolated sessions"""
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
from threading import Event

from .executions import check_cancelled
from .lco_prefetch import _Cancellation
from .lco_resources import download_workers, overlap_downloads


@contextmanager
def completed_downloads(count, fetch, session_factory, cancelled, pool, *, pipeline=False):
    """Yield indexed results as their sessions become available."""
    stopped = _Cancellation(cancelled if cancelled is not None else Event())
    pending = {}
    with ExitStack() as stack:
        def submit(index, session):
            check_cancelled(stopped)
            future = pool.submit(fetch, index, session, stopped)
            pending[future] = (index, session)

        def items():
            check_cancelled(stopped)
            indices = iter(range(count))
            slots = download_workers()
            if pipeline and overlap_downloads(slots):
                #overlap conversion with transfers
                slots += 1
            for _ in range(min(count, slots)):
                submit(next(indices), stack.enter_context(session_factory()))
            while pending:
                check_cancelled(stopped)
                done, _ = wait(pending, timeout=.2, return_when=FIRST_COMPLETED)
                while done:
                    check_cancelled(stopped)
                    future = done.pop()
                    index, session = pending.pop(future)
                    yield index, future.result()
                    del future
                    next_index = next(indices, None)
                    if next_index is not None:
                        submit(next_index, session)

        iterator = items()
        try:
            yield iterator
        finally:
            stopped.stopped.set()
            iterator.close()
            #leave other imports running
            wait([future for future in pending if not future.cancel()])


@contextmanager
def ordered_downloads(count, fetch, session_factory, cancelled):
    """fetch in parallel yield in order"""
    stopped = _Cancellation(cancelled)
    pool = None
    with ExitStack() as stack:
        first = stack.enter_context(session_factory())

        def items():
            nonlocal pool
            if not count:
                return
            check_cancelled(stopped)
            yield fetch(0, first, stopped)
            slots = min(download_workers(), count - 1)
            if slots <= 1:
                for index in range(1, count):
                    check_cancelled(stopped)
                    yield fetch(index, first, stopped)
                return
            sessions = [first, *(stack.enter_context(session_factory()) for _ in range(slots - 1))]
            pool = ThreadPoolExecutor(max_workers=slots, thread_name_prefix="archive-download")
            pending = deque(pool.submit(fetch, index, sessions[(index - 1) % slots], stopped)
                            for index in range(1, slots + 1))
            next_index = slots + 1
            overlap = overlap_downloads(slots)

            def refill():
                nonlocal next_index
                if next_index < count:
                    pending.append(pool.submit(fetch, next_index, sessions[(next_index - 1) % slots], stopped))
                    next_index += 1

            while pending:
                future = pending.popleft()
                result = future.result()
                del future
                check_cancelled(stopped)
                if overlap:
                    refill()
                yield result
                del result
                if not overlap:
                    refill()

        iterator = items()
        try:
            yield iterator
        finally:
            stopped.stopped.set()
            iterator.close()
            if pool is not None:
                pool.shutdown(wait=True, cancel_futures=True)
