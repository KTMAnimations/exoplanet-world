"""Saved index of public SPECULOOS-South host sequences; cache metadata, never FITS.

One archive query lists every public SPECULOOS science frame, at most once a day.
Afterwards, one calibration query per sequence screens whether its night has
bias, dark and flat frames. Unscreened sequences are listed without a verdict.
"""
from datetime import date, datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
from threading import Event, Lock, Thread
import time

from . import eso
from .eso import ArchiveUnavailable, MAX_FRAMES, MISSING_CALIBRATION, TOO_MANY, label_host, query
from .eso_metadata import TELESCOPES, listing_filter_error
from .lco_host_catalog import archive_host, catalog

VERSION = 1
# Our own ceiling, not one ESO publishes: one TAP request at a time, ten
# seconds apart, so screening stays a light load on the archive.
DAILY_REQUESTS = 500
REBUILD = 86400
RECHECK = 30 * 86400          # Look again for calibration that was missing.
RETRY = 3600
MAX_INDEX = 8 * 1024**2
FIELDS = ("id", "provider", "night", "telescope", "site", "camera", "filter", "exposure", "dataset_scope",
          "frames", "darks", "calibrated", "start", "end", "span_minutes", "airmass_min", "airmass_max", "seeing",
          "programme")


def public_run(record, screen=None):
    """A saved sequence as listed, re-resolved through the current host catalogue."""
    identity = label_host(record["object"])
    if not identity or record["frames"] < 10:
        return None
    if record.get("provider") != "eso" or not eso.HEX.fullmatch(record["id"]) or record["camera"] not in TELESCOPES:
        raise ValueError("Invalid ESO index record")
    try:
        search = query(identity["target"], record["night"], record["camera"])
    except ValueError:
        return None  # A catalogue name the search form cannot carry; never break the whole list.
    verdict = {"calibration_error": screen["error"]} if screen is not None else {}
    error = (listing_filter_error(record["filter"]) or (TOO_MANY if record["frames"] > MAX_FRAMES else None)
             or verdict.get("calibration_error"))
    return {**{key: record[key] for key in FIELDS}, **{k: v for k, v in identity.items() if k != "key"},
            "query": search, **verdict, "import_error": error}


def matches(run, text=None, night=None):
    if night and run["night"] != night:
        return False
    if text:
        wanted = text.strip().casefold()
        key = archive_host(text.strip())
        return ((key is not None and archive_host(run["host"]) == key)
                or wanted in run["target"].casefold() or wanted in run["host"].casefold())
    return True


class RecentSequences:
    def __init__(self, path=None, client=None):
        self.path = Path(path) if path is not None else None
        self.client = client or eso
        self.lock, self.stopping = Lock(), Event()
        self.thread = None
        self.loaded = False
        self.state = self._empty()

    @staticmethod
    def _empty():
        return {"version": VERSION, "runs": [], "screens": {}, "requests": [], "fetched_at": 0,
                "scanned_frames": 0, "error": None, "retry_after": 0}

    def _path(self):
        return self.path or Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "runtime/work"))) / "eso-index.json"

    def _load(self):
        if self.loaded:
            return
        path = self._path()
        if path.exists():
            if path.stat().st_size > MAX_INDEX:
                raise ValueError("ESO index needs maintenance; saved progress was preserved.")
            state = json.loads(path.read_text())
            if (state.get("version") != VERSION or not isinstance(state.get("runs"), list)
                    or not isinstance(state.get("screens"), dict) or not isinstance(state.get("requests"), list)):
                raise ValueError("ESO index needs maintenance; saved progress was preserved.")
            self.state = {**self._empty(), **state}
        self.loaded = True

    def _save(self):
        path = self._path()
        data = json.dumps(self.state, separators=(",", ":"))
        if len(data.encode()) > MAX_INDEX:
            raise ValueError("ESO index needs maintenance; saved progress was preserved.")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(data)
        temporary.replace(path)

    def _budget_left(self, now):
        return sum(stamp > now - 86400 for stamp in self.state["requests"]) < DAILY_REQUESTS

    def _pending_screen(self, now):
        # Newest nights first: those are the ones people look for.
        for record in sorted(self.state["runs"], key=lambda r: (r["night"], r["start"]), reverse=True):
            run = public_run(record)
            if run is None or run["import_error"]:
                continue
            screen = self.state["screens"].get(record["id"])
            if screen is None or screen["error"] and screen["checked"] < now - RECHECK:
                if record.get("screen_tried", 0) < now - RETRY:
                    return record
        return None

    def _next_work(self, now):
        if self.state.get("retry_after", 0) > now or not self._budget_left(now):
            return None
        if self.state["fetched_at"] < now - REBUILD:
            return "rebuild"
        return self._pending_screen(now)

    def step(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            self._load()
            self.state["requests"] = [stamp for stamp in self.state["requests"] if stamp > now - 86400]
            work = self._next_work(now)
            if work is None:
                return False
            if work != "rebuild":
                work["screen_tried"] = now
            self.state["requests"].append(now)
            self._save()  # A restart cannot reset the archive request budget.
        try:
            if work == "rebuild":
                records, scanned = self.client.index_runs(now=datetime.fromtimestamp(now, timezone.utc))
                with self.lock:
                    tried = {record["id"]: record.get("screen_tried", 0) for record in self.state["runs"]}
                    for record in records:
                        if tried.get(record["id"]):
                            record["screen_tried"] = tried[record["id"]]
                    ids = {record["id"] for record in records}
                    self.state.update(runs=records, fetched_at=now, scanned_frames=scanned,
                                      screens={key: value for key, value in self.state["screens"].items() if key in ids})
            else:
                try:
                    self.client.calibration_for(work, now=datetime.fromtimestamp(now, timezone.utc))
                    verdict = None
                except ArchiveUnavailable:
                    raise
                except ValueError as error:
                    if str(error) != MISSING_CALIBRATION:
                        raise
                    verdict = MISSING_CALIBRATION
                with self.lock:
                    self.state["screens"][work["id"]] = {"error": verdict, "checked": now}
            with self.lock:
                self.state["error"] = None
        except Exception as error:
            logging.getLogger(__name__).exception("ESO metadata refresh failed; retaining saved sequences")
            with self.lock:
                self.state["error"] = (str(error) if isinstance(error, ArchiveUnavailable)
                                       else "Could not refresh ESO. Saved observations are still available.")
                if isinstance(error, ArchiveUnavailable) or work == "rebuild":
                    self.state["retry_after"] = now + RETRY
        with self.lock:
            self._save()
        return True

    def _run(self):
        while not self.stopping.is_set():
            try:
                worked = self.step()
            except Exception:
                logging.getLogger(__name__).exception("ESO metadata index unavailable")
                worked = False
            if self.stopping.wait(10 if worked else 60):
                break

    def listing(self, *, background=True):
        with self.lock:
            self._load()
            now = time.time()
            work_due = self._next_work(now) is not None
            if background and (not self.thread or not self.thread.is_alive()) and not self.stopping.is_set():
                self.thread = Thread(target=self._run, daemon=True, name="eso-index")
                self.thread.start()
            runs = [run for record in self.state["runs"]
                    if (run := public_run(record, self.state["screens"].get(record["id"]))) is not None]
            runs.sort(key=lambda r: (r["night"], r["start"]), reverse=True)
            recent = sorted(stamp for stamp in self.state["requests"] if stamp > now - 86400)
            resume = max(recent[-DAILY_REQUESTS] + 86400 if len(recent) >= DAILY_REQUESTS else 0,
                         self.state.get("retry_after", 0))
            fetched = self.state["fetched_at"]
            return {"runs": runs, "truncated": False,
                    "updating": bool(work_due and self.thread and self.thread.is_alive()),
                    "catalogue_hosts": len(catalog()[1]), "catalogue_date": catalog()[0]["retrieved"],
                    "matched_hosts": len({run["host"] for run in runs}),
                    "indexed_frames": sum(run["frames"] for run in runs),
                    "scanned_frames": self.state["scanned_frames"],
                    "screened_sequences": sum("calibration_error" in run for run in runs),
                    "fetched_at": datetime.fromtimestamp(fetched, timezone.utc).isoformat() if fetched else None,
                    "next_search_at": resume if resume > now else None,
                    # An archive failure is reported only while its pause lasts.
                    "unavailable_reason": self.state["error"] if self.state.get("retry_after", 0) > now else None}

    def close(self):
        self.stopping.set()


index = RecentSequences()


def listing(*, background=True):
    return index.listing(background=background)


def search(text=None, night=None, *, background=True):
    """The saved listing narrowed to one planet/host and/or one observing night."""
    if night is not None and night != "":
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(night)):
            raise ValueError("Choose a valid observing night.")
        date.fromisoformat(night)
    result = index.listing(background=background)
    return {**result, "runs": [run for run in result["runs"] if matches(run, text, night)]}


def close():
    index.close()
