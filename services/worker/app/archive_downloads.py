"""Bounded downloads with ordered validation and cancellation before publication."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager

from .executions import check_cancelled
from .lco_prefetch import _Cancellation
from .lco_resources import download_workers, overlap_downloads


@contextmanager
def ordered_downloads(count, fetch, session_factory, cancelled):
    """Fetch(index, session, stop) in parallel; yield in manifest order.

    The consumer validates/admitting the first image before more are fetched.
    One Session per slot; overlap validation only with room for an extra buffer.
    On any validation/network error, stop and drain before closing Sessions.
    """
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
