"""Share anonymous archive transfers between overlapping selections."""
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
from time import monotonic

import requests

from .lco_resources import GIB, available_memory

MAX_AGE = 30 * 60
MAX_RECENT = 1024
SMALL_FRAME = 2 * 1024**2
DEFAULT_HEADERS = requests.utils.default_headers()


class FrameQueue:
    """balance the six existing frame workers"""

    _workers = ThreadPoolExecutor(max_workers=6, thread_name_prefix="noirlab-frame")
    _lock = Lock()
    _waiting = {}

    def __init__(self, files):
        #include typical request latency per frame
        self.costs = [2 * 1024**2 + (size if type(size) is int and size > 0 else 0)
                      for size in (item.get("bytes_expected") for item in files)]
        self.remaining = sum(self.costs)
        self.active = 0

    def _priority(self):
        #each waiting import gets two workers
        return self.active >= 4, self.active >= 2, self.active * self.remaining

    def submit(self, fetch, index, session, stopped):
        result = Future()
        with self._lock:
            self._workers.submit(self._dispatch)
            self._waiting[result] = self, fetch, index, session, stopped
        return result

    @classmethod
    def _dispatch(cls):
        with cls._lock:
            #preserve submission order on ties
            result = min(cls._waiting, key=lambda f: cls._waiting[f][0]._priority())
            queue, fetch, index, session, stopped = cls._waiting.pop(result)
            if not result.set_running_or_notify_cancel():
                return
            queue.active += 1
        try:
            value = fetch(index, session, stopped)
        except BaseException as error:
            result.set_exception(error)
        else:
            result.set_result(value)
        finally:
            with cls._lock:
                queue.active -= 1
                queue.remaining -= queue.costs[index]


def _anonymous(request, url):
    return (request is not None and request.method == "GET" and request.url == url and
            all(key in DEFAULT_HEADERS and value == DEFAULT_HEADERS[key] for key, value in request.headers.items()))


def public_request(session, url):
    """check anonymous request headers"""
    if session.cert or session.auth:
        return False
    try:
        request = session.prepare_request(requests.Request("GET", url))
    except (OSError, ValueError, requests.RequestException):
        return False
    return _anonymous(request, url) and request.headers == DEFAULT_HEADERS


def shareable(response, url, *, session=None):
    request = getattr(response, "request", None)
    if (not _anonymous(request, url) or response.status_code != 200 or response.history
            or session is not None and (session.cert or session.auth)):
        return False
    headers = response.headers
    if any(key in headers for key in ("Set-Cookie", "Pragma", "Expires", "Content-Range", "Age")):
        return False
    #archive varies on absent credentials
    vary = headers.get("Vary", "").strip().lower()
    if vary:
        fields = {name.strip() for name in vary.split(",")}
        if (not fields <= {"accept", "accept-encoding", "cookie", "origin"}
                or any(request.headers.get(key) != DEFAULT_HEADERS.get(key) for key in fields)):
            return False
    return headers.get("Cache-Control", "").lower().strip() in ("", "public")


def _key(item):
    return item["id"], item["role"], item["bytes_expected"]


class PublicTransfers:
    """Only accepted jobs can receive matching, freshly downloaded bytes."""

    def __init__(self):
        self.lock = Lock()
        self.pending = {}
        self.recent = OrderedDict()
        self.limit = GIB // 2
        self.used = 0
        self.next_cleanup = 0.

    def _purge(self, now, *, all_frames=False):
        if not all_frames and now < self.next_cleanup:
            return
        self.next_cleanup = now + 60
        while self.recent:
            if not all_frames and now - next(iter(self.recent.values()))[0] < MAX_AGE:
                break
            self._discard_oldest()
        for _, requested in self.pending.values():
            for key, entry in requested.items():
                if entry and (all_frames or now - entry[0] >= MAX_AGE):
                    self.used -= len(entry[1])
                    requested[key] = None

    def _discard_oldest(self):
        _, (_, data, _) = self.recent.popitem(last=False)
        self.used -= len(data)

    def cleanup(self):
        with self.lock:
            if self.used:
                self._purge(monotonic(), all_frames=(available_memory() or 0) < 6 * GIB)

    def _reserve(self, size, now):
        if (available_memory() or 0) < 6 * GIB + size:
            self._purge(now, all_frames=True)
            return False
        #unclaimed frames yield to pending imports
        while self.recent and self.used + size > self.limit:
            self._discard_oldest()
        if self.used + size > self.limit:
            return False
        self.used += size
        return True

    def watch(self, job, manifest, future):
        requested = {_key(f): None for f in manifest.get("files", [])
                     if type(f.get("bytes_expected")) is int and f["bytes_expected"] > 0}
        if not requested:
            return
        subscription = (manifest["id"], requested)
        with self.lock:
            self.pending[job] = subscription

        def finished(_):
            with self.lock:
                if self.pending.get(job) is subscription:
                    del self.pending[job]
                self.used -= sum(len(entry[1]) for entry in requested.values() if entry)
                requested.clear()

        future.add_done_callback(finished)

    def offer(self, job, run, item, data):
        if (type(item.get("bytes_expected")) is not int or type(data) is not bytes
                or not data or len(data) != item["bytes_expected"]):
            return
        key = _key(item)
        with self.lock:
            now = monotonic()
            self._purge(now)
            previous = self.recent.pop((run, key), None)
            if previous:
                self.used -= len(previous[1])
            delivered = False
            for peer, (selection, pending) in self.pending.items():
                if peer == job or run != selection or key not in pending or pending[key] is not None:
                    continue
                if not self._reserve(len(data), now):
                    return
                pending[key] = (now, data)
                delivered = True
            source = self.pending.get(job)
            if delivered or not source or source[0] != run or key in source[1] or len(data) > SMALL_FRAME:
                return
            if self._reserve(len(data), now):
                self.recent[run, key] = now, data, job
                if len(self.recent) > MAX_RECENT:
                    self._discard_oldest()

    def take(self, job, run, item):
        if type(item.get("bytes_expected")) is not int:
            return None
        with self.lock:
            recipient = self.pending.get(job)
            if recipient is None or recipient[0] != run:
                return None
            key = _key(item)
            if key not in recipient[1]:
                return None
            entry = recipient[1].pop(key)
            if entry is not None:
                started, data = entry
            else:
                saved = self.recent.get((run, key))
                if saved is None or saved[2] == job:
                    return None
                started, data, _ = self.recent.pop((run, key))
            self.used -= len(data)
            return data if monotonic() - started < MAX_AGE else None


transfers = PublicTransfers()
