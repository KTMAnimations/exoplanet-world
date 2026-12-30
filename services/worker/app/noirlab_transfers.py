"""Share anonymous archive transfers between overlapping selections."""
from threading import Lock
from time import monotonic

from .lco_resources import GIB, available_memory

MAX_AGE = 30 * 60


def shareable(response, url):
    request = getattr(response, "request", None)
    if (request is None or request.method != "GET" or request.url != url or response.status_code != 200
            or response.history or any(key.lower() not in {"user-agent", "accept", "accept-encoding", "connection"}
                                       for key in request.headers)):
        return False
    headers = response.headers
    if any(key in headers for key in ("Set-Cookie", "Pragma", "Expires", "Content-Range", "Age")):
        return False
    return (headers.get("Vary", "").lower().strip() in ("", "accept-encoding")
            and headers.get("Cache-Control", "").lower().strip() in ("", "public"))


def _key(item):
    return item["id"], item["role"], item["bytes_expected"]


class PublicTransfers:
    """Only accepted jobs can receive matching, freshly downloaded bytes."""

    def __init__(self):
        self.lock = Lock()
        self.pending = {}
        self.limit = GIB // 2
        self.used = 0
        self.next_cleanup = 0.

    def _purge(self, now, *, all_frames=False):
        if not all_frames and now < self.next_cleanup:
            return
        self.next_cleanup = now + 60
        for _, requested in self.pending.values():
            for key, entry in requested.items():
                if entry and (all_frames or now - entry[0] >= MAX_AGE):
                    self.used -= len(entry[1])
                    requested[key] = None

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
        if type(item.get("bytes_expected")) is not int or len(data) != item["bytes_expected"]:
            return
        key = _key(item)
        with self.lock:
            now = monotonic()
            self._purge(now)
            for peer, (selection, pending) in self.pending.items():
                if peer == job or run != selection or key not in pending or pending[key] is not None:
                    continue
                if (available_memory() or 0) < 6 * GIB + len(data):
                    self._purge(now, all_frames=True)
                    return
                if self.used + len(data) > self.limit:
                    return
                pending[key] = (now, data)
                self.used += len(data)

    def take(self, job, run, item):
        if type(item.get("bytes_expected")) is not int:
            return None
        with self.lock:
            recipient = self.pending.get(job)
            if recipient is None or recipient[0] != run:
                return None
            entry = recipient[1].pop(_key(item), None)
            if entry is None:
                return None
            started, data = entry
            self.used -= len(data)
            return data if monotonic() - started < MAX_AGE else None


transfers = PublicTransfers()
