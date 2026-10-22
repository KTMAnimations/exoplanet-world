"""Persistent, rate-bounded checks of public imaging for NASA hosts and candidates.

The chooser never calls a small frame sample an exhaustive host inventory.
Catalog lookups run outside reduction queues, retain older matches, and expose
coverage while the remaining names are checked. No FITS or signed URLs are saved.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
from threading import Event, Lock, Thread
import time

from .lco import api_json, frame_record, query, SOURCE
from .lco_host_catalog import catalog, host_key, source_names, refresh_catalog

DAILY_REQUESTS = 600  # LCO anonymous allowance: 1,000/day; leave room for searches/imports.
REFRESH_SECONDS = 6 * 3600
RECHECK_SECONDS = 7 * 86400
FAILURE_COOLDOWN = 300
RECENT_PREFIXES = ("WASP", "HAT", "HATS", "TOI", "NGTS", "KELT", "Qatar", "TrES",
                   "CoRoT", "K2-", "Kepler", "GJ", "LHS", "HD")


def target_record(raw):
    try:
        if not isinstance(raw.get("target_name"), str):
            return None
        _, hosts, aliases = catalog()
        key = aliases.get(host_key(raw["target_name"]))
        if key is None:
            return None
        host = hosts[key]
        # Validate the public original under its source OBJECT spelling first.
        frame = frame_record(raw, {**query(raw["target_name"]), "target": raw["target_name"]})
        if frame is None:
            return None
        return {"target": host["name"], "status": host["status"], "night": frame["night"],
                "observed_at": frame["observed_at"], "telescope": frame["telescope"],
                "camera": frame["camera"], "filter": frame["filter"], "exposure": frame["exposure"],
                "query": query(raw["target_name"], page="0")}
    except (ValueError, TypeError, KeyError):
        return None


def catalog_order(hosts):
    # Interleave name families and candidates: large Kepler/TOI catalogs must
    # not postpone smaller families until thousands of unrelated names finish.
    import re
    groups = {}
    for key, entry in hosts.items():
        family = re.match(r"[A-Za-z]+", entry["name"])
        group = (family[0].upper() if family else "Other", entry["status"])
        groups.setdefault(group, []).append(key)
    priority = {name: i for i, name in enumerate(("WASP", "TOI", "HAT", "HATS", "NGTS", "KELT", "QATAR", "TRES", "HD", "GJ", "K", "KEPLER"))}
    def natural(key):
        return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", hosts[key]["name"])]
    queues = [sorted(groups[group], key=natural) for group in sorted(groups, key=lambda group: (priority.get(group[0], 100), group))]
    return [queue[i] for i in range(max(map(len, queues), default=0)) for queue in queues if i < len(queue)]


class RecentTargets:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else None
        self.lock = Lock()
        self.stop = Event()
        self.thread = None
        self.loaded = False
        self.entries = {}
        self.requests = []
        self.samples = {}
        self.retry_after = {}
        self.used = 0
        self.next_refresh = 0
        self.error = None
        self.updated_at = None

    def _path(self):
        return self.path or Path(os.environ.get("EXORELAY_WORK_ROOT", "runtime/work")) / "lco-host-index.json"

    def _load(self):
        if self.loaded:
            return
        self.loaded = True
        _, hosts, _ = catalog()
        try:
            path = self._path()
            if path.stat().st_size > 16 * 1024 * 1024:
                return
            saved = json.loads(path.read_text())
            if saved.get("version") != 1 or not isinstance(saved.get("entries"), dict):
                return
            for key, item in saved["entries"].items():
                if key not in hosts or not isinstance(item, dict):
                    continue
                if (type(item.get("checked")) not in (int, float) or not math.isfinite(item["checked"])
                        or type(item.get("offset")) is not int or item["offset"] < 0):
                    continue
                record = item.get("record")
                if record is not None:
                    if (not isinstance(record, dict) or record.get("target") != hosts[key]["name"]
                            or not isinstance(record.get("query"), dict)):
                        continue
                    record = {field: record[field] for field in
                              ("target", "night", "observed_at", "telescope", "camera", "filter", "exposure", "query")}
                    record["query"] = query(**record["query"])
                    if not all(isinstance(record[field], str) for field in ("night", "observed_at", "telescope", "camera", "filter")):
                        continue
                self.entries[key] = {field: item.get(field) for field in ("checked", "offset", "record", "complete")}
            self.requests = [value for value in (saved.get("request_times") or [])
                             if type(value) in (int, float) and time.time() - 86400 < value <= time.time()]
            self.requests = self.requests[-DAILY_REQUESTS:]
            self.updated_at = saved.get("updated_at")
            self.retry_after = {key: value for key, value in (saved.get("retry_after") or {}).items()
                                if key in hosts and type(value) in (int, float) and value > time.time()}
            self.samples = {key: value for key, value in (saved.get("samples") or {}).items()
                            if key in RECENT_PREFIXES and type(value) in (int, float)}
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            self.entries = {}

    def _save(self):
        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"version": 1, "request_times": self.requests, "used": self.used,
                                         "updated_at": self.updated_at, "entries": self.entries, "samples": self.samples, "retry_after": self.retry_after}, separators=(",", ":")))
        temporary.replace(path)

    def _budget(self):
        cutoff = time.time() - 86400
        self.requests = [value for value in self.requests if value > cutoff]
        self.used = len(self.requests)
        return max(0, DAILY_REQUESTS - self.used)

    def _reserve(self):
        with self.lock:
            if not self._budget() or self.stop.is_set():
                return False
            self.requests.append(time.time())
            self.used = len(self.requests)
            self._save()  # Persist before sending: restarts/reloads do not reset the allowance.
            return True

    def _lookup(self, key):
        _, hosts, _ = catalog()
        names = source_names(hosts[key])
        with self.lock:
            item = dict(self.entries.get(key, {}))
        offset = item.get("offset", 0)
        if item.get("complete"):
            offset = 0
        if offset >= len(names):
            offset = 0
        if not names or not self._reserve():
            return None
        name = names[offset]
        started = time.time()
        try:
            payload = api_json(params={"target_name_exact": name, "reduction_level": 91,
                               "configuration_type": "EXPOSE", "public": "true", "limit": 1,
                               "ordering": "-observation_date", "pagination_style": "cursor"},
                               timeout=(3, 6), attempts=1)
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise ValueError("LCO returned an unreadable host lookup")
            records = [record for raw in payload["results"] if isinstance(raw, dict)
                       and (record := target_record(raw)) is not None and host_key(record["target"]) == key]
            record = max(records, key=lambda value: value["observed_at"], default=None)
            return key, {"record": record, "checked": time.time(), "offset": offset + 1,
                         "complete": record is not None or offset + 1 >= len(names), "started": started}
        except (ValueError, OSError):
            return key, None

    def _explore_recent(self):
        # Keep recent public hosts useful while exact checks backfill older
        # nights and every other catalog family. These samples never evict hosts.
        def sample(prefix):
            if not self._reserve():
                return prefix, None
            try:
                payload = api_json(params={"target_name": prefix, "reduction_level": 91,
                                   "configuration_type": "EXPOSE", "public": "true", "limit": 100,
                                   "ordering": "-observation_date", "pagination_style": "cursor"},
                                   timeout=(3, 12), attempts=1)
                if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                    raise ValueError("LCO returned an unreadable recent sample")
                return prefix, [record for raw in payload["results"] if isinstance(raw, dict)
                                and (record := target_record(raw)) is not None]
            except (OSError, ValueError):
                return prefix, None
        with self.lock:
            prefixes = [prefix for prefix in RECENT_PREFIXES
                        if time.time() - self.samples.get(prefix, 0) >= REFRESH_SECONDS]
            prefixes = prefixes[:self._budget()]
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="lco-recent-check") as pool:
            for future in as_completed([pool.submit(sample, prefix) for prefix in prefixes]):
                prefix, records = future.result()
                if records is None:
                    continue
                with self.lock:
                    self.samples[prefix] = time.time()
                    for record in records:
                        key = host_key(record["target"])
                        current = self.entries.get(key, {}).get("record")
                        if current is None or record["observed_at"] > current["observed_at"]:
                            self.entries[key] = {"record": record, "checked": time.time(),
                                                 "offset": 0, "complete": True}
                    self.updated_at = datetime.now(timezone.utc).isoformat()
                    self._save()

    def _update(self):
        try:
            try:
                refresh_catalog()
            except (OSError, ValueError):
                pass  # A catalog outage must not remove verified saved matches.
            _, hosts, _ = catalog()
            order = [key for key in catalog_order(hosts) if source_names(hosts[key])]
            self._explore_recent()
            failures = 0
            with ThreadPoolExecutor(max_workers=3, thread_name_prefix="lco-host-check") as pool:
                while not self.stop.is_set():
                    with self.lock:
                        remaining = self._budget()
                        now = time.time()
                        pending = [key for key in order if key not in self.entries and now >= self.retry_after.get(key, 0)]
                        pending += [key for key in order if key in self.entries and not self.entries[key].get("complete") and now >= self.retry_after.get(key, 0)]
                        expired = [key for key in order if key in self.entries and self.entries[key].get("complete")
                                   and now - self.entries[key]["checked"] >= RECHECK_SECONDS and now >= self.retry_after.get(key, 0)]
                        keys = (expired[:1] + pending)[:min(3, remaining)] or expired[:min(3, remaining)]
                        keys = list(dict.fromkeys(keys))
                    if not keys:
                        break
                    success = False
                    for future in as_completed([pool.submit(self._lookup, key) for key in keys]):
                        result = future.result()
                        if result is None:
                            continue
                        key, item = result
                        with self.lock:
                            if item is not None:
                                self.retry_after.pop(key, None)
                                started = item.pop("started")
                                current = self.entries.get(key, {})
                                # A normal search may add newer metadata while this
                                # request is in flight. Keep that verified result.
                                if current.get("checked", 0) > started:
                                    success = True
                                    continue
                                previous = current.get("record")
                                if previous is not None and item["record"] is not None and previous["observed_at"] > item["record"]["observed_at"]:
                                    item["record"] = previous
                                # A later alias can prove public data; do not discard a known
                                # host while trying other spellings after a negative refresh.
                                if item["record"] is None and previous is not None and not item["complete"]:
                                    item["record"] = previous
                                self.entries[key] = item
                                self.updated_at = datetime.now(timezone.utc).isoformat()
                                success = True
                            else:
                                # One slow host must not stall the rest of the catalog.
                                self.retry_after[key] = time.time() + FAILURE_COOLDOWN
                            self._save()
                    failures = 0 if success else failures + 1
                    if failures >= 2:
                        with self.lock:
                            self.error = "LCO checks are temporarily unavailable. Showing saved matches."
                        break
                    if self.stop.wait(.25):
                        break
        except (OSError, ValueError):
            with self.lock:
                self.error = "The host index could not be refreshed. Showing saved matches."
        finally:
            with self.lock:
                self.thread = None
                self.next_refresh = time.monotonic() + (FAILURE_COOLDOWN if self.error else REFRESH_SECONDS)

    def listing(self, refresh=False):
        with self.lock:
            self._load()
            data, hosts, _ = catalog()
            remaining = self._budget()
            if self.thread is None and remaining and (refresh or time.monotonic() >= self.next_refresh):
                self.error = None
                self.thread = Thread(target=self._update, name="lco-host-index", daemon=True)
                self.thread.start()
            records = [{**item["record"], "status": hosts[key]["status"],
                        "checked_at": datetime.fromtimestamp(item["checked"], timezone.utc).isoformat()}
                       for key, item in self.entries.items() if item.get("record") and key in hosts]
            records.sort(key=lambda item: (item["observed_at"], item["target"]), reverse=True)
            complete = sum(bool(item.get("complete")) for key, item in self.entries.items() if key in hosts)
            return {"targets": records, "fetched_at": self.updated_at, "source_url": SOURCE,
                    "partial": complete < len(hosts) or bool(self.error), "stale": bool(self.error),
                    "refreshing": self.thread is not None, "checked_hosts": sum(key in hosts for key in self.entries),
                    "complete_hosts": complete, "total_hosts": len(hosts),
                    "catalog_updated_at": data["retrieved"], "request_budget_remaining": remaining,
                    "notice": self.error}

    def close(self):
        self.stop.set()
        thread = self.thread
        if thread is not None:
            thread.join(timeout=8)

    def observe(self, frames):
        # Normal host searches contribute verified metadata without extra calls.
        with self.lock:
            self._load()
            for frame in frames:
                raw = {"id": frame["id"], "filename": frame["filename"], "observation_date": frame["observed_at"],
                       "public_date": "2000-01-01T00:00:00Z", "observation_day": frame["night"],
                       "target_name": frame["target"], "reduction_level": 91, "configuration_type": "EXPOSE",
                       "site_id": frame["site"], "telescope_id": frame["telescope_id"], "instrument_id": frame["camera"],
                       "primary_optical_element": frame["filter"], "exposure_time": frame["exposure"]}
                record = target_record(raw)
                if record is None:
                    continue
                key = host_key(record["target"])
                current = self.entries.get(key, {}).get("record")
                if current is None or record["observed_at"] > current["observed_at"]:
                    self.entries[key] = {"record": record, "checked": time.time(), "offset": 0, "complete": True}
                    self.updated_at = datetime.now(timezone.utc).isoformat()
            self._save()


recent_targets = RecentTargets()
