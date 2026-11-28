"""Resumable host searches; cache sequence metadata, never FITS or scratch URLs."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
from threading import Event, Lock, Thread
import time

from .liverpool import ArchiveUnavailable, MAX_FRAMES, SEARCH, archive, query
from .liverpool_metadata import exposure_error, listing_filter_error
from .lco_host_catalog import archive_host, archive_target, catalog, source_names

VERSION = 2
# Our own ceiling, not one Liverpool publishes: one catalogue search at a time,
# ten seconds apart, so indexing stays a light load on a small public archive.
DAILY_REQUESTS = 1000
RECHECK = 7 * 86400
OVERSIZED_RETRY = 30 * 86400   # A night with more frames than one request lists.
FIELDS = ("id", "provider", "target", "night", "telescope", "site", "camera", "filter", "exposure", "dataset_scope",
          "frames", "darks", "calibrated", "start", "end", "import_error", "query")


def identity(target):
    name = re.sub(r"(?:[_ ]field[_ ]cent(?:er|re)|[_ ]fld\d+)$", "", target, flags=re.I)
    key = archive_host(name)
    if key is None:
        return None
    host = catalog()[1][key]
    return {"host": host["name"], "host_status": host["status"], **archive_target(name)}


def public_run(run):
    host = identity(run["target"])
    if not host or run["frames"] < 10:
        return None
    search = query(**run["query"])
    if run.get("provider") != "liverpool" or not re.fullmatch(r"[a-f0-9]{64}", run["id"]):
        raise ValueError("Invalid Liverpool index record")
    # Only complete nights enter this cache. Re-evaluate filter eligibility so
    # newly reviewed profiles take effect without another archive request.
    return {**{key: run[key] for key in FIELDS}, **host, "query": search,
            **({"header_error": run["header_error"]} if "header_error" in run else {}),
            "import_error": listing_filter_error(run["camera"], run["filter"], run["night"])
            or exposure_error(run["camera"], run["start"][:10], run["exposure"]) or run.get("header_error")}


def search_key(search):
    return hashlib.sha256(json.dumps(search, sort_keys=True).encode()).hexdigest()


def host_names(host):
    names = source_names(host)
    # Archive matching is case-insensitive substring matching. A host name
    # already covers its planet suffix; retain distinct TIC/TOI/format aliases.
    return sorted(name for name in names if not any(
        other.casefold() in name.casefold() and (len(other), other) < (len(name), name) for other in names))


def initial_windows(today=None):
    end = ((today or datetime.now(timezone.utc).date()) + timedelta(days=1)).isoformat()
    return [{"instrument": instrument, "start": start, "end": end}
            for instrument, start in (("IO:O", "2012-07-01"), ("RISE", "2008-03-01"))]


def seed_entries():
    seed = Path(__file__).with_name("liverpool-sequences.json")
    return json.loads(seed.read_text())["sequences"] if seed.is_file() else []


class RecentTargets:
    def __init__(self, path=None, client=None):
        self.path = Path(path) if path is not None else None
        self.client = client or archive
        self.lock, self.stopping = Lock(), Event()
        self.thread = None
        self.loaded = False
        self.state = {"version": VERSION, "hosts": {}, "queries": {}, "requests": [], "error": None}
        self.hosts = None

    def _path(self):
        return self.path or Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "runtime/work"))) / "liverpool-index.json"

    def _load(self):
        if not self.loaded:
            path = self._path()
            if path.exists():
                if path.stat().st_size > 12 * 1024**2:
                    raise ValueError("Liverpool index needs maintenance; saved progress was preserved.")
                state = json.loads(path.read_text())
                if state.get("version") not in (1, VERSION) or not isinstance(state.get("queries"), dict):
                    raise ValueError("Liverpool index needs maintenance; saved progress was preserved.")
                if state["version"] == 1:
                    # Keep every verified night and the request budget. The old
                    # broad time windows did not measure catalog host coverage.
                    state = {**state, "version": VERSION, "hosts": {}}
                    state.pop("windows", None)
                if not isinstance(state.get("hosts"), dict):
                    raise ValueError("Liverpool index needs maintenance; saved progress was preserved.")
                self.state = state
            for entry in seed_entries():
                self.state["queries"].setdefault(search_key(entry["query"]), entry)
            if self.state.get("archive_endpoint") != SEARCH:
                # An outage on a retired endpoint must not delay recovery on
                # the current one. Preserve discoveries, coverage and budget.
                self.state.update(archive_endpoint=SEARCH, retry_after=0, error=None)
                items = [*self.state["queries"].values(),
                         *(w for h in self.state["hosts"].values() for w in h["windows"])]
                for item in items:
                    if item.get("error"):
                        item.update(retry_after=0, error=None)
            self.loaded = True
        hosts = catalog()[1]
        if hosts is not self.hosts:
            # A refreshed catalog must not reset completed unchanged hosts.
            for key, entry in self.state["hosts"].items():
                if key in hosts and entry["names"] != host_names(hosts[key]):
                    entry.update(names=host_names(hosts[key]), windows=initial_windows(), checked=0)
            self.hosts = hosts

    def _save(self):
        path = self._path()
        data = json.dumps(self.state, separators=(",", ":"))
        if len(data.encode()) > 12 * 1024**2:
            raise ValueError("Liverpool index needs maintenance; saved progress was preserved.")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(data)
        temporary.replace(path)

    def _next_work(self, now):
        if self.state.get("retry_after", 0) > now or sum(stamp > now - 86400 for stamp in self.state["requests"]) >= DAILY_REQUESTS:
            return None, None, None
        pending = next((item for item in self.state["queries"].values()
                        if not item["checked"] and item.get("retry_after", 0) <= now), None)
        if pending is not None:
            return pending, None, None
        # Saved nights whose calibration headers have not been read yet.
        pending = next((item for item in self.state["queries"].values()
                        if not item.get("screened") and item.get("screen_tried", 0) < now - 86400
                        and item.get("retry_after", 0) <= now), None)
        if pending is not None:
            return pending, None, None
        for key, host in self.state["hosts"].items():
            if key in self.hosts:
                window = next((w for w in host["windows"] if w.get("retry_after", 0) <= now), None)
                if window is not None:
                    return None, key, window
        known = {archive_host(item["query"]["target"]) for item in self.state["queries"].values()}
        candidates = sorted(self.hosts, key=lambda key: (key not in known,
            self.hosts[key]["status"] != "confirmed", not self.hosts[key]["name"].startswith(("WASP-", "HAT-", "TrES-")), key))
        for key in candidates:
            if key not in self.state["hosts"]:
                return None, key, None
        # Finish the first catalog pass before repeating completed host searches.
        stale = [(host["checked"], key) for key, host in self.state["hosts"].items()
                 if key in self.hosts and not host["windows"] and host["checked"] < now - RECHECK]
        if stale:
            return None, min(stale)[1], None
        pending = next((item for item in self.state["queries"].values()
                        if item["checked"] < now - RECHECK and item.get("retry_after", 0) <= now), None)
        return pending, None, None

    def step(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            self._load()
            self.state["requests"] = [stamp for stamp in self.state["requests"] if stamp > now - 86400]
            pending, key, window = self._next_work(now)
            if pending is None and key is None:
                return False
            if key is not None and window is None:
                host = self.state["hosts"].setdefault(key, {"checked": 0})
                host.update(names=host_names(self.hosts[key]), windows=initial_windows())
                window = host["windows"][0]
            item = pending if pending is not None else window
            self.state["requests"].append(now)
            self._save()  # A restart cannot reset the archive request budget.
        try:
            if pending is not None:
                listing = self.client.listing(**pending["query"], fresh=True)
                if listing["truncated"]:
                    # Too many frames to list is a property of this night, not a
                    # failed refresh: keep its saved rows and check again later.
                    logging.getLogger(__name__).warning("Liverpool night exceeds the complete-list limit: %s", pending["query"])
                    with self.lock:
                        pending.update(checked=now, retry_after=0, screened=True, error="Too many frames to list this night.")
                else:
                    runs = [visible for run in listing["runs"] if (visible := public_run(run)) is not None]
                    with self.lock:
                        pending.update(runs=runs, checked=now, retry_after=0, error=None, screen_tried=now,
                                       screened=all(run.get("import_error") or "header_error" in run for run in runs))
            else:
                start, end = date.fromisoformat(window["start"]), date.fromisoformat(window["end"])
                limit = MAX_FRAMES if (end - start).days == 1 else 1000
                frames, truncated = self.client.scan(window["instrument"], window["start"], window["end"],
                    targets=self.state["hosts"][key]["names"], limit=limit)
                with self.lock:
                    for frame in frames:
                        if not identity(frame["target"]):
                            continue
                        try:
                            search = query(frame["target"], frame["night"], frame["camera"])
                        except ValueError:
                            continue
                        self.state["queries"].setdefault(search_key(search), {"query": search, "checked": 0, "runs": []})
                    host = self.state["hosts"][key]
                    if truncated and (end - start).days == 1:
                        # One night cannot be split further, so the host stays unfinished. Its listed
                        # frames are saved above. Too many frames is a property of the night, not a
                        # failed refresh: ask again in a month instead of every hour.
                        logging.getLogger(__name__).warning("Liverpool night exceeds the complete-list limit: %s %s %s",
                                                            key, window["instrument"], window["start"])
                        window["retry_after"] = now + OVERSIZED_RETRY
                        window["error"] = "Too many frames to list this night."
                        truncated = None
                    else:
                        host["windows"].remove(window)
                    if truncated:
                        if frames:
                            # Isolate a populated night immediately instead of
                            # repeatedly bisecting years around the same frames.
                            # Still check both remaining intervals: completeness
                            # must not depend on the archive's sorting behavior.
                            night = date.fromisoformat(max(frame["night"] for frame in frames))
                            after = night + timedelta(days=1)
                            intervals = [(night, after), (start, night), (after, end)]
                        else:
                            middle = start + (end - start) // 2
                            intervals = [(middle, end), (start, middle)]
                        host["windows"][:0] = [{"instrument": window["instrument"], "start": a.isoformat(), "end": b.isoformat()}
                                               for a, b in intervals if a < b]
                    if not host["windows"]:
                        host["checked"] = now
            with self.lock:
                self.state["error"] = None
        except Exception as error:
            logging.getLogger(__name__).exception("Liverpool metadata refresh failed; retaining saved matches")
            with self.lock:
                item["retry_after"] = now + 3600
                item["error"] = str(error) if isinstance(error, ArchiveUnavailable) else "Could not refresh Liverpool. Saved observations are still available."
                if isinstance(error, ArchiveUnavailable):
                    self.state["retry_after"] = now + 3600
                self.state["error"] = item["error"]
        with self.lock:
            self._save()
        return True

    def _run(self):
        while not self.stopping.is_set():
            try:
                worked = self.step()
            except Exception:
                logging.getLogger(__name__).exception("Liverpool metadata index unavailable")
                worked = False
            # Remain resumable without an open browser, including after the
            # daily request allowance or a temporary archive failure clears.
            if self.stopping.wait(10 if worked else 60):
                break

    def listing(self, *, background=True):
        with self.lock:
            self._load()
            now = time.time()
            work_due = any(item is not None for item in self._next_work(now))
            if background and (not self.thread or not self.thread.is_alive()) and not self.stopping.is_set():
                self.thread = Thread(target=self._run, daemon=True, name="liverpool-index")
                self.thread.start()
            runs = {run["id"]: public_run(run) for item in self.state["queries"].values() for run in item["runs"]}
            runs = sorted((r for r in runs.values() if r), key=lambda r: (r["night"], r["start"]), reverse=True)
            recent = sorted(stamp for stamp in self.state["requests"] if stamp > now - 86400)
            resume = max(recent[-DAILY_REQUESTS] + 86400 if len(recent) >= DAILY_REQUESTS else 0,
                         self.state.get("retry_after", 0))
            return {"runs": runs, "truncated": False,
                    "updating": bool(work_due and self.thread and self.thread.is_alive()),
                    "catalogue_hosts": len(self.hosts), "catalogue_date": catalog()[0]["retrieved"],
                    "searched_hosts": sum(bool(host["checked"]) for key, host in self.state["hosts"].items() if key in self.hosts),
                    "next_search_at": resume if resume > now else None,
                    # An archive failure is reported only while its one-hour pause lasts. After
                    # that the search may simply be waiting for the daily allowance, and the
                    # archive has not been asked again.
                    "unavailable_reason": self.state["error"] if self.state.get("retry_after", 0) > now else None}

    def learn(self, listing):
        """Keep a live archive read of a saved night, so a sequence found unusable
        during a search or an import is marked in the saved list straight away."""
        if listing.get("truncated"):
            return
        with self.lock:
            self._load()
            item = self.state["queries"].get(search_key(query(**listing["query"])))
            if item is None:
                return
            runs = [visible for run in listing["runs"] if (visible := public_run(run)) is not None]
            item.update(runs=runs, screened=all(run.get("import_error") or "header_error" in run for run in runs))
            self._save()

    def close(self):
        self.stopping.set()


recent_targets = RecentTargets()
archive.on_listing = recent_targets.learn
