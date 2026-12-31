"""bounded prefetch with ordered publishing"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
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
    """yield verified frames in completion order"""
    from .archive_downloads import completed_downloads
    from .lco import MAX_FILE, download_image, requests, safe_download
    from .lco_resources import download_limit

    progress_lock = Lock()
    completed = 0
    reported = None
    next_report = 0.
    pending = None

    def emit(label, count):
        progress(3 + int(12 * count / len(files)), f"{label} LCO FITS {count} of {len(files)}")
        return monotonic() + 2.

    def update(label, stopped):
        nonlocal reported, next_report, pending
        with progress_lock:
            check_cancelled(stopped)
            count = completed
            if pending is not None:
                #keep one periodic write in flight
                if label == "Downloading" and count < len(files) and not pending.done():
                    return
                next_report = pending.result()
                pending = None
                check_cancelled(stopped)
            current = (label, count)
            if current == reported:
                return
            #coalesce writes between download milestones
            milestone = reported is None or count == len(files) or (count == 1 and reported[1] == 0)
            if not milestone and label != "Retrying" and reported[0] != "Retrying" and monotonic() < next_report:
                return
            if not milestone and label == reported[0] == "Downloading":
                pending = writer.submit(emit, label, count)
            else:
                next_report = emit(label, count)
            reported = current

    def fetch(index, session, stopped):
        check_cancelled(stopped)
        frame = files[index]
        url = raw_by_id[frame['id']].get('url', '')
        if not safe_download(url, frame['filename']):
            raise ValueError('This LCO frame changed or is no longer public. Search again; no frames were skipped.')
        saved = cache.read_verified(frame, min(MAX_FILE, download_limit()))
        update("Checking saved" if saved else "Downloading", stopped)
        if saved is not None:
            return saved
        data = download_image(session, url, root, stopped, lambda *_: update("Retrying", stopped), index, len(files))
        check_cancelled(stopped)
        return data, None

    def items(downloads):
        nonlocal completed
        for index, result in downloads:
            check_cancelled(cancelled)
            yield index, result
            del result
            completed += 1
            update("Downloading", cancelled)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="lco-progress") as writer:
        try:
            with completed_downloads(len(files), fetch, requests.Session, cancelled, check_first=True) as downloads, \
                    closing(items(downloads)) as iterator:
                yield iterator
        except BaseException as error:
            #preserve both failures across cancellation
            if pending is not None:
                failure = pending.exception()
                if failure is not None and failure is not error:
                    raise error from failure
            raise
        if pending is not None:
            pending.result()
