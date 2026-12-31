"""bounded downloads with isolated sessions"""
from collections import OrderedDict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
import re
from threading import Event, Lock
from time import monotonic

from .executions import check_cancelled
from .lco_prefetch import _Cancellation
from . import lco_resources


UNCHECKED = object()
_retry_warnings = OrderedDict()
_warning_lock = Lock()
_warning_limit = 8192


def download_workers():
    return lco_resources.download_workers()


def overlap_downloads(workers):
    return lco_resources.overlap_downloads(workers)


def remember_retry_warnings(verified, checks):
    """Keep only pixel warnings from interrupted imports."""
    with _warning_lock:
        for receipt in verified.values():
            identity, _ = receipt
            if identity in checks:
                _retry_warnings[receipt] = checks[identity][1]
                _retry_warnings.move_to_end(receipt)
        while len(_retry_warnings) > _warning_limit:
            _retry_warnings.popitem(last=False)


def retry_warning(receipt):
    #match file identity and verified digest
    with _warning_lock:
        return _retry_warnings.get(receipt, UNCHECKED)


def import_progress(report, cancelled):
    """Coalesce redundant writes while preserving progress transitions."""
    lock = Lock()
    previous, next_report = None, 0.

    def update(percent, message):
        nonlocal previous, next_report
        with lock:
            check_cancelled(cancelled)
            frames = re.fullmatch(r"((?:Downloading|Checking saved) (?:\w+ )?FITS) (\d+) of (\d+)", message)
            key = (percent, frames[1], frames[3]) if frames else (percent, message)
            intermediate = 1 < int(frames[2]) < int(frames[3]) if frames else message.startswith("Waiting for another ")
            now = monotonic()
            if intermediate and previous == key and now < next_report:
                return
            report(percent, message)
            previous, next_report = key, now + 1.

    return update


@contextmanager
def completed_downloads(count, fetch, session_factory, cancelled, pool=None, *,
                        pipeline=False, check_first=False, extra_buffers=0):
    """Yield indexed results as their sessions become available."""
    stopped = _Cancellation(cancelled if cancelled is not None else Event())
    pending = {}
    with ExitStack() as stack:
        def submit(index, session):
            check_cancelled(stopped)
            future = pool.submit(fetch, index, session, stopped)
            pending[future] = (index, session)

        def items():
            nonlocal pool
            check_cancelled(stopped)
            indices = iter(range(count))
            if check_first:
                if not count:
                    return
                first = stack.enter_context(session_factory())
                index = next(indices)
                yield index, fetch(index, first, stopped)
                check_cancelled(stopped)
            slots = download_workers()
            if check_first:
                slots = min(count - 1, slots)
                if slots <= 1:
                    for index in indices:
                        check_cancelled(stopped)
                        yield index, fetch(index, first, stopped)
                    return
            overlap = (check_first or pipeline) and overlap_downloads(slots)
            if pipeline and overlap:
                #reserve the spare buffer for conversion
                slots += 1
                if extra_buffers and slots == 5:
                    #one gibibyte per additional buffer
                    capacity = (lco_resources.available_memory() or 0) // lco_resources.GIB
                    slots += min(extra_buffers, max(0, capacity - slots))
            slots = min(count - int(check_first), slots)
            if not slots:
                return
            early = check_first and not pipeline and overlap
            if pool is None:
                pool = stack.enter_context(ThreadPoolExecutor(max_workers=slots, thread_name_prefix="archive-download"))
            for pos in range(slots):
                submit(next(indices), first if check_first and pos == 0 else stack.enter_context(session_factory()))
            while pending:
                check_cancelled(stopped)
                done, _ = wait(pending, timeout=.2, return_when=FIRST_COMPLETED)
                while done:
                    check_cancelled(stopped)
                    future = done.pop()
                    index, session = pending.pop(future)
                    result = future.result()
                    del future
                    next_index = next(indices, None)
                    if early and next_index is not None:
                        submit(next_index, session)
                    yield index, result
                    del result
                    if not early and next_index is not None:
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
