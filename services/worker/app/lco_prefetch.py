"""Bounded original-file prefetch; the importer validates/publishes in order."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from threading import Event, Lock

from .executions import check_cancelled


class _Cancellation:
    def __init__(self, parent):
        self.parent = parent
        self.stopped = Event()

    def is_set(self):
        return self.stopped.is_set() or self.parent.is_set()

    def wait(self, seconds):
        while not self.is_set():
            if seconds <= 0:
                return False
            interval = min(.1, seconds)
            self.parent.wait(interval)
            seconds -= interval
        return True


@contextmanager
def prefetch_images(files, raw_by_id, cache, root, cancelled, progress):
    from .lco import MAX_FILE, download_image, requests, safe_download
    from .lco_resources import download_limit, download_workers

    stopped = _Cancellation(cancelled)
    progress_lock = Lock()
    completed = 0

    def update(_percentage, message):
        with progress_lock:
            check_cancelled(stopped)
            progress(3 + int(12 * completed / len(files)), message)

    def fetch(index, session):
        check_cancelled(stopped)
        frame = files[index]
        url = raw_by_id[frame['id']].get('url', '')
        if not safe_download(url, frame['filename']):
            raise ValueError('This LCO frame changed or is no longer public. Search again; no frames were skipped.')
        data = cache.read(frame, min(MAX_FILE, download_limit()))
        saved = data is not None
        update(0, f"{'Checking saved' if saved else 'Downloading'} LCO FITS {index + 1} of {len(files)}")
        if not saved:
            data = download_image(session, url, root, stopped, update, index, len(files))
        check_cancelled(stopped)
        return data, saved

    with ExitStack() as stack:
        first_session = stack.enter_context(requests.Session())
        pool = None

        def items():
            nonlocal completed, pool
            # Establish the real camera size, memory/storage admission and a
            # recoverable first file before starting concurrent downloads.
            yield fetch(0, first_session)
            completed = 1
            slots = min(download_workers(), len(files) - 1)
            if slots <= 1:
                for index in range(1, len(files)):
                    yield fetch(index, first_session)
                    completed = index + 1
                return
            sessions = [first_session, *(stack.enter_context(requests.Session()) for _ in range(slots - 1))]
            pool = ThreadPoolExecutor(max_workers=slots, thread_name_prefix='lco-download')
            pending = deque(pool.submit(fetch, index, sessions[(index - 1) % slots]) for index in range(1, slots + 1))
            next_index = slots + 1
            while pending:
                future = pending.popleft()
                result = future.result()
                check_cancelled(stopped)
                yield result
                # Drop the consumed buffer before filling its slot. Ordered
                # retirement also guarantees each Session has only one caller.
                del future, result
                completed += 1
                if next_index < len(files):
                    pending.append(pool.submit(fetch, next_index, sessions[(next_index - 1) % slots]))
                    next_index += 1

        iterator = items()
        try:
            yield iterator
        finally:
            stopped.stopped.set()
            iterator.close()
            if pool is not None:
                pool.shutdown(wait=True, cancel_futures=True)
