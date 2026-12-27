"""bounded prefetch with ordered publishing"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from threading import Event, Lock
from time import monotonic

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
    """yield bytes with verified digest"""
    from .lco import MAX_FILE, download_image, requests, safe_download
    from .lco_resources import download_limit, download_workers, overlap_downloads

    stopped = _Cancellation(cancelled)
    progress_lock = Lock()
    completed = 0
    reported = None
    next_report = 0.

    def update(_percentage, message):
        nonlocal reported, next_report
        with progress_lock:
            check_cancelled(stopped)
            label = "Retrying" if message.startswith("Retrying") else "Checking saved" if message.startswith("Checking saved") else "Downloading"
            count = completed
            current = (label, count)
            if current == reported:
                return
            #coalesce writes between download milestones
            milestone = reported is None or count == len(files) or (count == 1 and reported[1] == 0)
            if not milestone and label != "Retrying" and reported[0] != "Retrying" and monotonic() < next_report:
                return
            progress(3 + int(12 * count / len(files)), f"{label} LCO FITS {count} of {len(files)}")
            reported = current
            next_report = monotonic() + 2.

    def fetch(index, session):
        check_cancelled(stopped)
        frame = files[index]
        url = raw_by_id[frame['id']].get('url', '')
        if not safe_download(url, frame['filename']):
            raise ValueError('This LCO frame changed or is no longer public. Search again; no frames were skipped.')
        saved = cache.read_verified(frame, min(MAX_FILE, download_limit()))
        update(0, f"{'Checking saved' if saved else 'Downloading'} LCO FITS {index + 1} of {len(files)}")
        if saved is None:
            data = download_image(session, url, root, stopped, update, index, len(files))
            digest = None
        else:
            data, digest = saved
        check_cancelled(stopped)
        return data, digest

    with ExitStack() as stack:
        first_session = stack.enter_context(requests.Session())
        pool = None

        def items():
            nonlocal completed, pool
            #check first file before concurrent downloads
            yield fetch(0, first_session)
            completed = 1
            update(0, "Downloading")
            slots = min(download_workers(), len(files) - 1)
            if slots <= 1:
                for index in range(1, len(files)):
                    yield fetch(index, first_session)
                    completed = index + 1
                    update(0, "Downloading")
                return
            sessions = [first_session, *(stack.enter_context(requests.Session()) for _ in range(slots - 1))]
            pool = ThreadPoolExecutor(max_workers=slots, thread_name_prefix='lco-download')
            pending = deque(pool.submit(fetch, index, sessions[(index - 1) % slots]) for index in range(1, slots + 1))
            next_index = slots + 1
            overlap = overlap_downloads(slots)

            def submit_next():
                nonlocal next_index
                if next_index < len(files):
                    pending.append(pool.submit(fetch, next_index, sessions[(next_index - 1) % slots]))
                    next_index += 1

            while pending:
                future = pending.popleft()
                result = future.result()
                del future
                check_cancelled(stopped)
                #refill buffer while consumer validates
                if overlap:
                    submit_next()
                yield result
                del result
                completed += 1
                update(0, "Downloading")
                if not overlap:
                    submit_next()

        iterator = items()
        try:
            yield iterator
        finally:
            stopped.stopped.set()
            iterator.close()
            if pool is not None:
                pool.shutdown(wait=True, cancel_futures=True)
