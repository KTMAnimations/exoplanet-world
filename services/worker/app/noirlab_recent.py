"""resumable noirlab host searches cache metadata only"""
import logging
import os
from pathlib import Path
import json
from threading import Event, Lock, Thread
import time

from . import noirlab
from .archive_host_positions import positions as saved_positions, refresh_positions
from .lco_host_catalog import catalog
from .noirlab_metadata import GEOMETRY_ERROR, SOI_LAYOUTS, layout_for

VERSION = 1
GEOMETRY_REVISION = 2
#one request per ten seconds
DAILY_REQUESTS = 3000
RECHECK = 30 * 86400
RADIUS = .05                     #search radius in degrees
NORTH_LIMIT = 40.                #ctio and pachon sit at 30 south
PRIORITY = ("WASP-", "HAT-P-", "HATS-", "TrES-", "KELT-", "XO-")
MAX_BYTES = 16 * 1024**2
FIELDS = ("id", "provider", "target", "host", "host_status", "status", "night", "telescope", "site", "camera", "filter",
          "archive_filter", "band", "exposure", "exposures", "dataset_scope", "frames", "darks", "calibrated", "start", "end",
          "span_minutes", "airmass_min", "airmass_max", "seeing", "layout", "screened", "calibration", "import_error", "query",
          "off_field")


def night_key(query):
    return f"{query['telescope']}/{query['instrument']}/{query['night']}"


def public_run(run):
    if run.get("provider") != "noirlab" or run.get("frames", 0) + run.get("off_field", 0) < noirlab.MINIMUM_FRAMES:
        return None
    return {key: run[key] for key in FIELDS if key in run}


class RecentTargets:
    def __init__(self, path=None, client=None, positions=None):
        self.path = Path(path) if path is not None else None
        self.client = client or noirlab.client
        self.positions = positions or saved_positions
        self.lock, self.stopping = Lock(), Event()
        self.thread = None
        self.loaded = False
        self.refreshed = 0
        self.state = {"version": VERSION, "geometry_revision": GEOMETRY_REVISION,
                      "hosts": {}, "nights": {}, "requests": [], "error": None, "retry_after": 0}

    def _path(self):
        return self.path or Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "runtime/work")) / "noirlab-index.json"

    def _load(self):
        if self.loaded:
            return
        path = self._path()
        if path.exists():
            if path.stat().st_size > MAX_BYTES:
                raise ValueError("NOIRLab index needs maintenance; saved progress was preserved.")
            state = json.loads(path.read_text())
            if (state.get("version") != VERSION or not isinstance(state.get("hosts"), dict)
                    or not isinstance(state.get("nights"), dict) or not isinstance(state.get("requests"), list)):
                raise ValueError("NOIRLab index needs maintenance; saved progress was preserved.")
            if state.get("geometry_revision", 0) < GEOMETRY_REVISION:
                #recheck affected nights within budget
                for night in state["nights"].values():
                    if any(run.get("import_error") == GEOMETRY_ERROR or run.get("layout") in SOI_LAYOUTS for run in night["runs"]):
                        night["checked"] = 0
                state["geometry_revision"] = GEOMETRY_REVISION
            self.state = state
        self.loaded = True

    def _save(self):
        data = json.dumps(self.state, separators=(",", ":"))
        if len(data.encode()) > MAX_BYTES:
            raise ValueError("NOIRLab index needs maintenance; saved progress was preserved.")
        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(data)
        temporary.replace(path)

    def _hosts(self):
        """catalog hosts observable from chile"""
        hosts, located = catalog()[1], self.positions()
        return {key: {"key": key, "name": host["name"], "status": host["status"], "ra": located[key][0], "dec": located[key][1]}
                for key, host in hosts.items() if key in located and located[key][1] <= NORTH_LIMIT}

    @staticmethod
    def _order(host):
        priority = host["name"].startswith(PRIORITY)
        return (not (host["status"] == "confirmed" and priority), host["status"] != "confirmed", host["name"].casefold())

    def _budget_used(self, now):
        return sum(stamp > now - 86400 for stamp in self.state["requests"]) >= DAILY_REQUESTS

    def _next_work(self, now, hosts):
        if self.state.get("retry_after", 0) > now or self._budget_used(now):
            return None, None
        nights = self.state["nights"]
        pending_night = None
        for key, item in nights.items():
            if not item["checked"] and item.get("retry_after", 0) <= now:
                if any(run.get("import_error") == GEOMETRY_ERROR for run in item["runs"]):
                    return "night", key
                pending_night = pending_night or key
        for key, item in nights.items():
            if (item["checked"] and item.get("unscreened") and item.get("screen_tried", 0) < now - 86400
                    and item.get("retry_after", 0) <= now):
                return "screen", key
        if pending_night:
            return "night", pending_night
        searched = self.state["hosts"]
        #never searched hosts in priority order
        pending = [host for key, host in hosts.items()
                   if not searched.get(key, {}).get("checked") and searched.get(key, {}).get("retry_after", 0) <= now]
        if pending:
            return "host", min(pending, key=self._order)["key"]
        stale = [(entry["checked"], key) for key, entry in searched.items()
                 if key in hosts and entry["checked"] < now - RECHECK and entry.get("retry_after", 0) <= now]
        if stale:
            return "host", min(stale)[1]
        stale = [(item["checked"], key) for key, item in nights.items()
                 if item["checked"] < now - RECHECK and item.get("retry_after", 0) <= now]
        return ("night", min(stale)[1]) if stale else (None, None)

    def step(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            self._load()
            hosts = self._hosts()
            self.state["requests"] = [stamp for stamp in self.state["requests"] if stamp > now - 86400]
            kind, key = self._next_work(now, hosts)
            if kind is None:
                return False
            self.state["requests"].append(now)
            self._save()  #restart cannot reset request budget
            item = self.state["hosts"].setdefault(key, {"checked": 0, "nights": []}) if kind == "host" else self.state["nights"][key]
        try:
            if kind == "host":
                host = hosts[key]
                rows, truncated = self.client.position_search(host["ra"], host["dec"], RADIUS)
                found = noirlab.candidate_nights(rows)
                with self.lock:
                    for night in found:
                        query = {k: night[k] for k in ("telescope", "instrument", "night")}
                        entry = self.state["nights"].setdefault(night_key(query), {"query": query, "hosts": [], "checked": 0, "runs": []})
                        if key not in entry["hosts"]:
                            entry["hosts"].append(key)
                            entry["checked"] = 0  #relist night for its new host
                    item.update(checked=now, nights=[night_key(night) for night in found], retry_after=0, error=None,
                                **({"truncated": True} if truncated else {}))
            elif kind == "night":
                query = item["query"]
                rows = self.client.night_rows(query["telescope"], query["instrument"], query["night"])
                runs, unscreened = {}, {}
                #reuse unchanged verified detector headers
                layouts = {run["id"]: run["layout"] for run in item["runs"] if not item["checked"]
                           and run.get("screened") and run.get("layout") in SOI_LAYOUTS}
                for host_key in item["hosts"]:
                    if host_key not in hosts:
                        continue
                    for run in noirlab.group_runs(rows, hosts[host_key]):
                        visible = public_run(run)
                        if visible is not None:
                            runs[run["id"]] = visible
                            if not run["screened"] and run["id"] in layouts:
                                visible.update(layout=layouts[run["id"]], screened=True)
                            elif not run["screened"]:
                                unscreened[run["id"]] = run["science_md5"][0]
                with self.lock:
                    item.update(runs=sorted(runs.values(), key=lambda r: r["start"]), unscreened=unscreened,
                                checked=now, retry_after=0, error=None)
            else:
                run_id, md5 = next(iter(item["unscreened"].items()))
                layout = layout_for(self.client.header(md5))
                with self.lock:
                    item["unscreened"].pop(run_id, None)
                    item.update(retry_after=0, error=None)
                    for run in item["runs"]:
                        if run["id"] == run_id:
                            run.update(layout=layout, screened=True)
                            if layout is None:
                                run["import_error"] = GEOMETRY_ERROR
            with self.lock:
                self.state["error"] = None
                self.state.pop("read_timeout", None)
        except Exception as error:
            logging.getLogger(__name__).exception("NOIRLab metadata refresh failed; retaining saved matches")
            with self.lock:
                unavailable = isinstance(error, noirlab.ArchiveUnavailable)
                #isolate one slow night or header
                timed_out = kind in ("night", "screen") and isinstance(error, noirlab.ArchiveReadTimeout)
                isolated = timed_out and not self.state.get("read_timeout")
                if timed_out:
                    self.state["read_timeout"] = True
                item["retry_after"] = now + (120 if isolated and not item.get("error") else 3600)
                item["error"] = str(error) if unavailable else "Could not refresh NOIRLab. Saved observations are still available."
                if kind == "screen" and not timed_out:
                    item["screen_tried"] = now
                if unavailable and not isolated:
                    self.state["retry_after"] = now + 3600
                self.state["error"] = item["error"]
        with self.lock:
            self._save()
        return True

    def _run(self):
        while not self.stopping.is_set():
            if time.time() - self.refreshed > 6 * 3600:
                self.refreshed = time.time()
                try:
                    refresh_positions()  #weekly and nasa not in budget
                except Exception:
                    logging.getLogger(__name__).exception("Host positions unavailable")
            try:
                worked = self.step()
            except Exception:
                logging.getLogger(__name__).exception("NOIRLab metadata index unavailable")
                worked = False
            if self.stopping.wait(10 if worked else 60):
                break

    def listing(self, *, background=True):
        with self.lock:
            self._load()
            now = time.time()
            hosts = self._hosts()
            work_due = self._next_work(now, hosts)[0] is not None
            if background and (not self.thread or not self.thread.is_alive()) and not self.stopping.is_set():
                self.thread = Thread(target=self._run, daemon=True, name="noirlab-index")
                self.thread.start()
            runs = {run["id"]: run for item in self.state["nights"].values() for run in item["runs"]}
            visible = (public_run(run) for run in runs.values() if public_run(run))
            runs = sorted((run for run in noirlab.combine_exposures(visible) if run["frames"] >= noirlab.MINIMUM_FRAMES),
                          key=lambda r: (r["night"], r["start"]), reverse=True)
            recent = sorted(stamp for stamp in self.state["requests"] if stamp > now - 86400)
            resume = max(recent[-DAILY_REQUESTS] + 86400 if len(recent) >= DAILY_REQUESTS else 0, self.state.get("retry_after", 0))
            if not work_due and resume <= now:
                resume = min((item["retry_after"] for item in self.state["nights"].values()
                              if item.get("retry_after", 0) > now and (not item["checked"] or item.get("unscreened"))
                              and item.get("screen_tried", 0) < now - 86400), default=0)
            return {"runs": runs, "truncated": False,
                    "updating": bool(work_due and self.thread and self.thread.is_alive()),
                    "catalogue_hosts": len(hosts),
                    "searched_hosts": sum(bool(entry["checked"]) for key, entry in self.state["hosts"].items() if key in hosts),
                    "next_search_at": resume if resume > now else None,
                    "unavailable_reason": self.state["error"] if self.state.get("retry_after", 0) > now else None}

    def close(self):
        self.stopping.set()


recent_targets = RecentTargets()
#module entry points for worker
listing = recent_targets.listing
close = recent_targets.close
