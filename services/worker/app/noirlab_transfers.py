"""Share anonymous archive transfers between overlapping selections."""
from threading import Lock
from time import monotonic

import requests

from .lco_resources import GIB, available_memory

MAX_AGE = 30 * 60
DEFAULT_HEADERS = requests.utils.default_headers()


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
