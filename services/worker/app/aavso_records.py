"""Count the records in AAVSO's public exoplanet database since Exoplanet World's first submission.

AAVSO numbers its exoplanet records in sequence and each has a public page.
A page that loads is a record; one that answers with AAVSO's server error is
not counted. The count resumes from the last number checked, so a refresh only
requests the records added since the previous one.
"""
import json
import logging
import os
from pathlib import Path
from threading import Event, Lock, Thread
import time

import requests

RECORD = "https://apps.aavso.org/exosite/g/{}/"
FIRST = 18673  # Exoplanet World's first submission, 2026-10-09.
# Every number from FIRST to 20123 was requested on 2026-11-25. These answered
# with AAVSO's server error twice; all the others loaded.
SEED_NEXT = 20124
SEED_ERRORS = (18676, 18697, 18708, 18727, 18782, 18810, 18814, 18866, 18879, 18903, 18904, 18929, 18930, 18931,
               18933, 18934, 18938, 18963, 19005, 19038, 19077, 19087, 19097, 19144, 19145, 19154, 19155, 19161,
               19171, 19222, 19253, 19257, 19306, 19327, 19507, 19525, 19544, 19568, 19576, 19703, 19728, 19745,
               19765, 19834, 19946, 20012, 20056)
VERSION = 1
REFRESH = 3 * 3600
RECHECK = 7 * 86400
LOOKAHEAD = 8       # Numbers checked past a missing one before treating it as the end.
ROUND_LIMIT = 300   # Requests in one refresh.


def page_status(number):
    try:
        with requests.get(RECORD.format(number), stream=True, timeout=(10, 30), allow_redirects=False,
                          headers={"User-Agent": "exoplanet-world-record-count"}) as response:
            return response.status_code
    except requests.RequestException:
        return None


class RecordCount:
    def __init__(self, path=None, status=page_status, pause=0.5):
        self.path = Path(path) if path is not None else None
        self.status, self.pause = status, pause
        self.lock, self.stopping, self.wake = Lock(), Event(), Event()
        self.thread = None
        self.state = None
        self.forced = 0

    def _path(self):
        return self.path or Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "runtime/work"))) / "aavso-record-count.json"

    def _load(self):
        if self.state is None:
            state = None
            try:
                state = json.loads(self._path().read_text())
            except (OSError, ValueError):
                pass
            if not isinstance(state, dict) or state.get("version") != VERSION or state.get("first") != FIRST:
                state = {"version": VERSION, "first": FIRST, "next": SEED_NEXT, "errors": list(SEED_ERRORS),
                         "missing": [], "checked": 0, "rechecked": time.time()}
            self.state = state

    def _save(self):
        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state))
        temporary.replace(path)

    def refresh(self, now=None):
        """Check the numbers issued since the last refresh. Returns False when AAVSO could not be read."""
        now = time.time() if now is None else now
        with self.lock:
            self._load()
            state = {**self.state, "errors": list(self.state["errors"]), "missing": list(self.state["missing"])}
        budget = [ROUND_LIMIT]
        site_ok = []

        def status(number):
            if budget[0] <= 0 or self.stopping.is_set():
                return None
            budget[0] -= 1
            if self.pause:
                time.sleep(self.pause)
            return self.status(number)

        def record_error(number):
            # During an outage every page answers 500. Believe one only while a known record loads.
            if not site_ok:
                site_ok.append(status(FIRST) == 200)
            return site_ok[0]

        complete = True
        if now - state["rechecked"] >= RECHECK:
            for kind in ("errors", "missing"):
                for number in list(state[kind]):
                    result = status(number)
                    if result == 200:
                        state[kind].remove(number)
                    elif result not in (404, 500):
                        complete = False
            if complete:
                state["rechecked"] = now
        while complete:
            number = state["next"]
            result = status(number)
            if result == 200:
                state["next"] += 1
            elif result == 500 and record_error(number):
                state["errors"].append(number)
                state["next"] += 1
            elif result == 404:
                ahead = [(later, status(later)) for later in range(number + 1, number + 1 + LOOKAHEAD)]
                if any(found is None for _, found in ahead):
                    complete = False
                found = next((later for later, code in ahead if code in (200, 500)), None)
                if found is None or not complete:
                    break  # The newest record has been counted.
                state["missing"].extend(range(number, found))
                state["next"] = found
            else:
                complete = False
        if complete:
            state["checked"] = now
        with self.lock:
            self.state = state
            self._save()
        return complete

    def _run(self):
        while not self.stopping.is_set():
            try:
                asked = self.wake.is_set()
                self.wake.clear()
                with self.lock:
                    self._load()
                    now = time.time()
                    # A submission of ours newer than the count asks for an early refresh.
                    early = asked and now - self.forced >= 300
                    due = early or now - self.state["checked"] >= REFRESH
                if early:
                    self.forced = now
                if due and not self.refresh():
                    logging.getLogger(__name__).warning("AAVSO record count could not be refreshed; keeping the saved count")
            except Exception:
                logging.getLogger(__name__).exception("AAVSO record count unavailable")
            self.wake.wait(900)

    def summary(self, *, background=True, seen=None):
        with self.lock:
            self._load()
            if seen is not None and seen >= self.state["next"]:
                self.wake.set()
            if background and (not self.thread or not self.thread.is_alive()) and not self.stopping.is_set():
                self.thread = Thread(target=self._run, daemon=True, name="aavso-record-count")
                self.thread.start()
            state = self.state
            excluded = sorted({*state["errors"], *state["missing"]})
            return {"first": state["first"], "through": state["next"] - 1,
                    "records": state["next"] - state["first"] - len(excluded),
                    "excluded": excluded, "checked": state["checked"] or None}

    def close(self):
        self.stopping.set()
        self.wake.set()


record_count = RecordCount()
