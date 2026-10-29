"""Small, resumable archive index. Only metadata is cached, never FITS or URLs."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
from threading import Event, Lock, Thread
import time

from .liverpool import archive, query
from .lco_host_catalog import archive_host, archive_target, catalog

VERSION = 1
DAILY_REQUESTS = 240
RECHECK = 7 * 86400
FIELDS = ("id", "provider", "target", "night", "telescope", "site", "camera", "filter", "exposure", "dataset_scope",
          "frames", "darks", "calibrated", "start", "end", "import_error", "query")


def identity(target):
    # These explicit archive suffixes describe the pointing, not another star.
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
    return {**{key: run[key] for key in FIELDS}, **host, "query": search}


def search_key(search):
    return hashlib.sha256(json.dumps(search, sort_keys=True).encode()).hexdigest()


def initial_windows(today=None):
    today = today or datetime.now(timezone.utc).date()
    return [{"instrument": instrument, "start": f"{year}-01-01", "end": f"{year + 1}-01-01", "checked": 0}
            for year in range(today.year, 2007, -1) for instrument in ("IO:O", "RISE")
            if instrument == "RISE" or year >= 2012]


class RecentTargets:
    def __init__(self, path=None, client=None):
        self.path = Path(path) if path is not None else None
        self.client = client or archive
        self.lock, self.stopping = Lock(), Event()
        self.thread = None
        self.loaded = False
        self.state = {"version": VERSION, "windows": [], "queries": {}, "requests": [], "error": None}

    def _path(self):
        return self.path or Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "runtime/work"))) / "liverpool-index.json"

    def _load(self):
        if self.loaded:
            return
        path = self._path()
        if path.exists():
            if path.stat().st_size > 12 * 1024**2:
                raise ValueError("Liverpool index needs maintenance; saved progress was preserved.")
            state = json.loads(path.read_text())
            if state.get("version") != VERSION or not isinstance(state.get("windows"), list) or not isinstance(state.get("queries"), dict):
                raise ValueError("Liverpool index needs maintenance; saved progress was preserved.")
            self.state = state
        else:
            seed = Path(__file__).with_name("liverpool-sequences.json")
            if seed.is_file():
                for entry in json.loads(seed.read_text())["sequences"]:
                    self.state["queries"][search_key(entry["query"])] = entry
        known = {(w["instrument"], w["start"], w["end"]) for w in self.state["windows"]}
        self.state["windows"] += [w for w in initial_windows() if (w["instrument"], w["start"], w["end"]) not in known]
        self.loaded = True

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
        if sum(stamp > now - 86400 for stamp in self.state["requests"]) >= DAILY_REQUESTS:
            return None, None
        pending = next((item for item in self.state["queries"].values()
                        if item.get("retry_after", 0) <= now and item["checked"] < now - RECHECK), None)
        window = None
        if pending is None:
            window = next((w for w in self.state["windows"] if not w.get("done") and w.get("retry_after", 0) <= now), None)
            if window is None:
                window = next((w for w in self.state["windows"] if not w.get("split") and w.get("checked", 0) < now - RECHECK and w.get("retry_after", 0) <= now), None)
        return pending, window

    def step(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            self._load()
            self.state["requests"] = [stamp for stamp in self.state["requests"] if stamp > now - 86400]
            # Verify discovered nights promptly. Failed refreshes preserve the old rows.
            pending, window = self._next_work(now)
            if pending is None and window is None:
                return False
            item = pending if pending is not None else window
            self.state["requests"].append(now)
            self._save()  # A restart cannot reset the archive request budget.
        try:
            if pending is not None:
                listing = self.client.listing(**pending["query"], fresh=True)
                if listing["truncated"]:
                    raise ValueError("A Liverpool night exceeds the complete-list limit.")
                runs = [visible for run in listing["runs"] if (visible := public_run(run)) is not None]
                with self.lock:
                    pending.update(runs=runs, checked=now, retry_after=0, error=None)
            else:
                start, end = date.fromisoformat(window["start"]), date.fromisoformat(window["end"])
                limit = 10000 if (end - start).days == 1 else 1000
                frames, truncated = self.client.scan(window["instrument"], window["start"], window["end"], limit=limit)
                with self.lock:
                    for frame in frames:
                        if not identity(frame["target"]):
                            continue
                        try:
                            search = query(frame["target"], frame["night"], frame["camera"])
                        except ValueError:
                            continue
                        self.state["queries"].setdefault(search_key(search), {"query": search, "checked": 0, "runs": []})
                    window.update(checked=now, done=True, retry_after=0, incomplete=truncated)
                    if truncated and (end - start).days > 1:
                        middle = start + (end - start) // 2
                        keys = {(w["instrument"], w["start"], w["end"]) for w in self.state["windows"]}
                        for first, last in ((middle, end), (start, middle)):
                            child = {"instrument": window["instrument"], "start": first.isoformat(), "end": last.isoformat(), "checked": 0}
                            if (child["instrument"], child["start"], child["end"]) not in keys:
                                self.state["windows"].append(child)
                        window["split"] = True
            with self.lock:
                self.state["error"] = None
        except Exception:
            logging.getLogger(__name__).exception("Liverpool metadata refresh failed; retaining saved matches")
            with self.lock:
                item["retry_after"] = now + 3600
                item["error"] = "Could not refresh Liverpool. Saved observations are still available."
                self.state["error"] = item["error"]
        with self.lock:
            self._save()
        return True

    def _run(self):
        try:
            for _ in range(24):
                if self.stopping.is_set() or not self.step() or self.stopping.wait(2):
                    break
        except Exception:
            logging.getLogger(__name__).exception("Liverpool metadata index unavailable")

    def listing(self, *, background=True):
        with self.lock:
            self._load()
            work_due = any(item is not None for item in self._next_work(time.time()))
            if background and work_due and (not self.thread or not self.thread.is_alive()) and not self.stopping.is_set():
                self.thread = Thread(target=self._run, daemon=True, name="liverpool-index")
                self.thread.start()
            runs = {run["id"]: public_run(run) for item in self.state["queries"].values() for run in item["runs"]}
            runs = sorted((r for r in runs.values() if r), key=lambda r: (r["night"], r["start"]), reverse=True)
            return {"runs": runs, "truncated": False, "updating": bool(self.thread and self.thread.is_alive()),
                    "catalogue_hosts": len(catalog()[1]), "catalogue_date": catalog()[0]["retrieved"],
                    "checked_windows": sum(bool(w.get("checked")) for w in self.state["windows"]),
                    "pending_windows": sum(not w.get("done") for w in self.state["windows"]),
                    "unavailable_reason": self.state["error"]}

    def close(self):
        self.stopping.set()


recent_targets = RecentTargets()
