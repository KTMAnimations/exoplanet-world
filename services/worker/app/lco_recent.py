"""rate bounded checks of public imaging"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from copy import deepcopy
from functools import lru_cache
import json
import logging
import hashlib
import re
import math
import os
from pathlib import Path
from threading import Event, Lock, Thread, Timer
import time

from .lco import Archive, api_json, frame_record, group_runs, query, stamp, SOURCE
from .lco_host_catalog import archive_host, archive_target, catalog, host_key, source_names, refresh_catalog
from . import lco_discovery
from .lco_credentials import configured as credentials_configured, page_size, daily_requests, AUTHENTICATED_DAILY_REQUESTS

REFRESH_SECONDS = 6 * 3600
RECHECK_SECONDS = 7 * 86400
FAILURE_COOLDOWN = 300
SAVE_SECONDS = 60  #big index rewrites once a minute
RECENT_PREFIXES = ("WASP", "HAT", "HATS", "TOI", "NGTS", "KELT", "Qatar", "TrES",
                   "CoRoT", "K2-", "Kepler", "GJ", "LHS", "HD", "TIC")


def target_record(raw):
    try:
        if not isinstance(raw.get("target_name"), str):
            return None
        _, hosts, _ = catalog()
        key = archive_host(raw["target_name"])
        if key is None:
            return None
        host = hosts[key]
        #validate original under source object name
        frame = frame_record(raw, {**query(raw["target_name"]), "target": raw["target_name"]})
        if frame is None:
            return None
        return {"target": host["name"], "status": host["status"], "night": frame["night"],
                "observed_at": frame["observed_at"], "telescope": frame["telescope"],
                "camera": frame["camera"], "filter": frame["filter"], "exposure": frame["exposure"],
                "query": query(raw["target_name"], page="0")}
    except (ValueError, TypeError, KeyError):
        return None



def sequence_key(search):
    return hashlib.sha256(json.dumps(search, sort_keys=True).encode()).hexdigest()


def public_run(run, search, checked):
    """publish only fully counted importable streams"""
    try:
        clean = query(**search)
    except (KeyError, ValueError, TypeError):
        return None
    return _validated_run(run, clean, checked, _public_target)


def _public_target(name):
    if archive_host(name) in catalog()[1]:
        return archive_target(name)


def _validated_run(run, clean, checked, identify):
    try:
        target = identify(run["target"])
        if (target is None or not re.fullmatch(r"[a-f0-9]{64}", run["id"])
                or run.get("incomplete") or run.get("import_error")
                or run.get("provider") != "lco" or run.get("calibrated") is not True
                or type(run.get("frames")) is not int or run["frames"] < 5
                or clean["start"] != run["night"] or clean["end"] != run["night"]
                or any(clean.get(field) != run.get(field) for field in ("camera", "filter", "site"))
                or not all(clean.get(field) for field in ("camera", "filter", "site", "telescope_id"))):
            return None
        fields = ("id", "provider", "dataset_scope", "target", "night", "site", "telescope",
                  "camera", "filter", "exposure", "start", "end", "frames", "darks", "calibrated")
        return {**{field: run[field] for field in fields}, "query": dict(clean),
                **target,
                "request_ids": run.get("request_ids", []),
                "checked_at": datetime.fromtimestamp(checked, timezone.utc).isoformat()}
    except (KeyError, ValueError, TypeError):
        return None


def catalog_order(hosts):
    #interleave name families to avoid starvation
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
        self.load_error = None
        self.entries = {}
        self.sequences = {}
        self.histories = {}
        self.discovery = {}
        self.client = Archive(api=self._sequence_request, remember=False, page_size=page_size)
        self.requests = []
        self.samples = {}
        self.retry_after = {}
        self.used = 0
        self.next_refresh = 0
        self.error = None
        self.updated_at = None
        self.visible_sequences = {}
        self.saved_at = None
        self.dirty = False
        self.flush_timer = None

    def _path(self):
        return self.path or Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "runtime/work")) / "lco-host-index.json"

    def _load(self):
        if self.loaded:
            return
        if self.load_error:
            self.entries, self.sequences, self.histories, self.discovery = {}, {}, {}, {}
            self.requests, self.samples, self.retry_after = [], {}, {}
            self.visible_sequences = {}
        self.loaded = True
        data, hosts, _ = catalog()
        try:
            path = self._path()
            #full catalog outgrows the old size cap
            with path.open() as stream:
                saved = json.load(stream)
            if saved.get("version") != 1 or not isinstance(saved.get("entries"), dict):
                raise ValueError("Unsupported LCO index")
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
            #reuse labels only during this restore
            lookup = lru_cache(maxsize=8192)(archive_host)
            identify = lru_cache(maxsize=8192)(_public_target)
            for item in (saved.get("sequences") or {}).values():
                clean = query(**item["query"])
                if lookup(clean["target"]) not in hosts:
                    continue
                if not clean["start"] or clean["start"] != clean["end"] or not all(clean.get(field) for field in ("camera", "filter", "site", "telescope_id")):
                    continue
                checked = float(item.get("checked", 0))
                if not math.isfinite(checked) or checked < 0:
                    continue
                runs = item.get("runs")
                key = sequence_key(clean)
                validated = None
                if isinstance(runs, list):
                    validated = []
                    #recheck older noncanonical searches as before
                    canonical = clean == item["query"]
                    for run in runs:
                        visible = _validated_run(run, clean, checked, identify) if canonical else public_run(run, clean, checked)
                        if visible is not None:
                            validated.append(visible)
                self.sequences[key] = {"query": clean, "checked": checked,
                    "retry_after": float(item.get("retry_after", 0)),
                    "runs": validated,
                    "excluded": max(0, int(item.get("excluded", 0))), "latest": str(item.get("latest", ""))}
                self.visible_sequences[key] = (validated, dict(clean), checked, data, validated or [])
            #upgrade old host only cache
            if not self.sequences:
                for item in self.entries.values():
                    record = item.get("record")
                    match = re.fullmatch(r"LCO ([A-Z0-9_.+-]+) ([A-Za-z0-9_.+-]+)", record["telescope"]) if record else None
                    if match:
                        self._enqueue(record, match[1].lower(), match[2])
            for key, item in (saved.get("histories") or {}).items():
                if not isinstance(item, dict) or item.get("host", key) not in hosts:
                    continue
                search = query(item["target"])
                self.histories[sequence_key({"target": search["target"]})] = {"target": search["target"],
                    "host": item.get("host", key), "offset": max(0, int(item.get("offset", 0))),
                    "checked": float(item.get("checked", 0)), "done": bool(item.get("done")),
                    "retry_after": float(item.get("retry_after", 0))}
            self.discovery = {lco_discovery.window_key(item): item for item in (saved.get("discovery") or {}).values()
                              if lco_discovery.valid_window(item, RECENT_PREFIXES)}
            for item in self.entries.values():
                if item.get("record"):
                    self._schedule_history(item["record"])
            self.requests = [value for value in (saved.get("request_times") or [])
                             if type(value) in (int, float) and time.time() - 86400 < value <= time.time()]
            self.requests = self.requests[-AUTHENTICATED_DAILY_REQUESTS:]
            self.updated_at = saved.get("updated_at")
            self.retry_after = {key: value for key, value in (saved.get("retry_after") or {}).items()
                                if key in hosts and type(value) in (int, float) and value > time.time()}
            self.samples = {key: value for key, value in (saved.get("samples") or {}).items()
                            if key in RECENT_PREFIXES and type(value) in (int, float)}
            self.load_error = None
        except FileNotFoundError:
            self.load_error = None  #first scan has no checkpoint
        except (OSError, ValueError, TypeError, AttributeError, KeyError, MemoryError):
            if not self.load_error:
                logging.getLogger(__name__).warning("Could not restore the saved LCO index; preserving its checkpoint", exc_info=True)
            self.loaded = False  #repaired checkpoint can retry in place
            self.load_error = "The saved LCO index could not be loaded. Existing progress has been preserved."

    def _save(self):
        if self.load_error:
            return  #never overwrite unreadable checkpoint
        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"version": 1, "request_times": self.requests, "used": self.used,
                                         "updated_at": self.updated_at, "entries": self.entries, "sequences": self.sequences,
                                         "histories": self.histories, "discovery": self.discovery,
                                         "samples": self.samples, "retry_after": self.retry_after}, separators=(",", ":")))
        temporary.replace(path)
        self.saved_at = time.monotonic()
        self.dirty = False

    def _changed(self):
        #caller holds lock, writes within minute
        if self.load_error:
            return
        self.dirty = True
        wait = 0 if self.saved_at is None else self.saved_at + SAVE_SECONDS - time.monotonic()
        if wait <= 0:
            self._save()
            return
        if self.flush_timer is None:
            self.flush_timer = Timer(wait, self._flush)
            self.flush_timer.daemon = True
            self.flush_timer.start()

    def _flush(self):
        with self.lock:
            self.flush_timer = None
            if self.dirty:
                self._save()

    def _budget(self):
        cutoff = time.time() - 86400
        self.requests = [value for value in self.requests if value > cutoff]
        self.used = len(self.requests)
        return max(0, daily_requests() - self.used)

    def _reserve(self):
        with self.lock:
            if self.load_error:
                raise ValueError(self.load_error)
            if not self._budget() or self.stop.is_set():
                return False
            self.requests.append(time.time())
            self.used = len(self.requests)
            self._changed()  #allowance saved within a minute
            return True

    def _enqueue(self, record, site, telescope):
        search = query(record["query"]["target"], record["night"], record["night"],
                       "", grouping="night",
                       camera=record["camera"], filter=record["filter"], site=site, telescope_id=telescope)
        key = sequence_key(search)
        item = self.sequences.get(key)
        latest = record["observed_at"]
        if item is None:
            self.sequences[key] = {"query": search, "checked": 0, "retry_after": 0, "runs": None, "excluded": 0, "latest": latest}
            return True
        if latest > item.get("latest", ""):
            item["latest"] = latest
            if item["checked"] and latest > max((run["end"] for run in item.get("runs") or []), default=""):
                item.update(checked=0, retry_after=0, runs=None)
            return True
        return False

    def _schedule_history(self, record):
        key = sequence_key({"target": record["query"]["target"]})
        if key in self.histories:
            return False
        self.histories[key] = {"target": record["query"]["target"], "host": host_key(record["target"]),
                               "offset": 0, "checked": 0, "done": False, "retry_after": 0}
        return True

    def _discover_raw(self, raw):
        record = target_record(raw)
        if record is not None:
            with self.lock:
                self._enqueue(record, raw["site_id"], raw["telescope_id"])
                self._schedule_history(record)
                key = host_key(record["target"])
                current = self.entries.get(key, {}).get("record")
                if current is None or record["observed_at"] > current["observed_at"]:
                    self.entries[key] = {"record": record, "checked": time.time(), "offset": 0, "complete": True}
        return record

    def _sequence_request(self, **kwargs):
        if not self._reserve():
            raise ValueError("LCO metadata allowance is exhausted.")
        return api_json(**kwargs, timeout=(3, 12), attempts=1)

    def _harvest(self, rows, *, more=False, offset=0, window=None):
        """count closed nights from fetched metadata"""
        raw = [row for row in rows if isinstance(row, dict)]
        records, frames, seen = [], [], set()
        for row in raw:
            record = self._discover_raw(row)
            if record is None:
                continue
            records.append(record)
            frame = frame_record(row, {**query(row["target_name"]), "target": row["target_name"]})
            if frame and frame["id"] not in seen:
                frames.append(frame)
                seen.add(frame["id"])
        runs = group_runs(frames, raw[-1].get("observation_day") if raw and more else None,
                          raw[0].get("observation_day") if raw and offset else None, combine_requests=True)
        complete = {}
        now = time.time()
        with self.lock:
            for run in runs:
                if run["incomplete"]:
                    continue
                if window:
                    night = stamp(run["night"])
                    if (stamp(window["start"]) > night - timedelta(days=1)
                            or stamp(window["end"]) < night + timedelta(days=2)):
                        continue  #date window might cut the night
                first = run["files"][0]
                scoped = query(first["target"], first["night"], first["night"], "", grouping="night",
                    camera=first["camera"], filter=first["filter"], site=first["site"], telescope_id=first["telescope_id"])
                complete.setdefault(sequence_key(scoped), []).append(run)
            for sequence, grouped in complete.items():
                state = self.sequences.get(sequence)
                if not state or state.get("latest", "") > max(run["end"] for run in grouped):
                    continue
                state.update(checked=now, retry_after=0,
                    runs=[visible for run in grouped if (visible := public_run(run, state["query"], now)) is not None],
                    excluded=sum(run["frames"] < 5 for run in grouped))
        return records

    def _check_sequence(self, key):
        with self.lock:
            search = dict(self.sequences[key]["query"])
        try:
            #new frames can invalidate fresh totals
            with self.client.lock:
                self.client.cache.pop(json.dumps(search, sort_keys=True), None)
            listing = self.client.listing(**search, resolve_aliases=False)
            now = time.time()
            runs = [visible for run in listing["runs"] if (visible := public_run(run, search, now)) is not None]
            complete = not listing.get("truncated") and not any(run.get("incomplete") for run in listing["runs"])
            with self.lock:
                latest = self.sequences[key].get("latest", "")
                if latest and latest > max((run.get("end", "") for run in listing["runs"]), default=""):
                    complete, runs = False, []
                self.sequences[key].update(runs=runs, checked=now if complete else 0,
                    retry_after=0 if complete else now + FAILURE_COOLDOWN,
                    excluded=sum(not run.get("incomplete") and run["frames"] < 5 for run in listing["runs"]),
                    latest=max(latest, max((run.get("end", "") for run in listing["runs"]), default="")))
                self.updated_at = datetime.now(timezone.utc).isoformat()
                self._changed()
            return True
        except (OSError, ValueError):
            with self.lock:
                #keep verified dataset through outages
                self.sequences[key]["retry_after"] = time.time() + FAILURE_COOLDOWN
                self._changed()
            return False

    def _browse_history(self):
        #resume pages across all nights
        with self.lock:
            now = time.time()
            keys = [key for key, item in self.histories.items() if now >= item["retry_after"]
                    and (not item["done"] or now - item["checked"] >= RECHECK_SECONDS)]
            if not keys or not self._budget():
                return False
            key = min(keys, key=lambda key: self.histories[key]["checked"])
            item = dict(self.histories[key])
            if item["done"]:
                item["offset"] = 0
        if not self._reserve():
            return False
        try:
            size = page_size()
            #keep source name containment for hosts
            payload = api_json(params={"OBJECT": item["target"], "RLEVEL": 91, "OBSTYPE": "EXPOSE",
                "limit": size, "offset": item["offset"], "ordering": "-observation_date"},
                timeout=(3, 12), attempts=1)
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise ValueError("LCO returned an unreadable observing history")
            more = bool(payload.get("next")) or len(payload["results"]) >= size
            self._harvest(payload["results"], more=more, offset=item["offset"])
            with self.lock:
                self.histories[key] = {**item, "offset": item["offset"] + len(payload["results"]),
                    "checked": now, "done": not more, "retry_after": 0}
                self.updated_at = datetime.now(timezone.utc).isoformat()
                self._changed()
        except (OSError, ValueError):
            with self.lock:
                self.histories[key]["retry_after"] = time.time() + FAILURE_COOLDOWN
                self._changed()
        return True

    def _count_sequences(self, limit=2):
        with self.lock:
            now = time.time()
            keys = sorted((key for key, item in self.sequences.items()
                           if now >= item.get("retry_after", 0) and
                           (not item["checked"] or now - item["checked"] >= RECHECK_SECONDS)),
                          key=lambda key: (bool(self.sequences[key]["checked"]),
                                           -int(self.sequences[key]["query"]["end"].replace("-", ""))))
            keys = keys[:min(limit, self._budget())]
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="lco-sequence-count") as pool:
            list(pool.map(self._check_sequence, keys))
        return bool(keys)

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
            payload = api_json(params={"target_name_iexact": name, "reduction_level": 91,
                               "configuration_type": "EXPOSE", "public": "true", "limit": 1,
                               "ordering": "-observation_date", "pagination_style": "cursor"},
                               timeout=(3, 15), attempts=1)
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise ValueError("LCO returned an unreadable host lookup")
            records = [record for raw in payload["results"] if isinstance(raw, dict)
                       and (record := self._discover_raw(raw)) is not None and host_key(record["target"]) == key]
            record = max(records, key=lambda value: value["observed_at"], default=None)
            return key, {"record": record, "checked": time.time(), "offset": offset + 1,
                         "complete": record is not None or offset + 1 >= len(names), "started": started}
        except (ValueError, OSError):
            return key, None

    def _explore_recent(self):
        #recent samples never evict hosts
        def sample(prefix):
            if not self._reserve():
                return prefix, None
            try:
                payload = api_json(params={"target_name": prefix, "reduction_level": 91,
                                   "configuration_type": "EXPOSE", "public": "true", "limit": page_size(),
                                   "ordering": "-observation_date", "pagination_style": "cursor"},
                                   timeout=(3, 12), attempts=1)
                if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                    raise ValueError("LCO returned an unreadable recent sample")
                return prefix, self._harvest(payload["results"],
                    more=bool(payload.get("next")) or len(payload["results"]) >= page_size())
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
                    self._changed()

    def _browse_archive(self, limit=2):
        #time spread windows reach old hosts
        with self.lock:
            now = time.time()
            if self.discovery and all(item["done"] for item in self.discovery.values()) and now - max(
                    item["checked"] for item in self.discovery.values()) >= RECHECK_SECONDS:
                self.discovery = {}
            for item in lco_discovery.windows(RECENT_PREFIXES):
                self.discovery.setdefault(lco_discovery.window_key(item), item)
            keys = sorted((key for key, item in self.discovery.items() if not item["done"]
                           and now >= item["retry_after"]), key=lambda key: (self.discovery[key]["depth"],
                                                                           self.discovery[key]["checked"]))
            keys = keys[:min(limit, self._budget())]
        for key in keys:
            with self.lock:
                item = dict(self.discovery[key])
            if not self._reserve():
                break
            try:
                size = page_size()
                payload = api_json(params=lco_discovery.parameters(item, limit=size), timeout=(3, 12), attempts=1)
                if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                    raise ValueError("LCO returned an unreadable archive window")
                params = lco_discovery.parameters(item, limit=size)
                self._harvest(payload["results"],
                    more=bool(payload.get("next")) or len(payload["results"]) >= size,
                    offset=item["offset"], window=params)
                updated, children = lco_discovery.advance(item, len(payload["results"]),
                    bool(payload.get("next")) or len(payload["results"]) >= size, time.time())
                with self.lock:
                    self.discovery[key] = updated
                    for child in children:
                        self.discovery.setdefault(lco_discovery.window_key(child), child)
                    self.updated_at = datetime.now(timezone.utc).isoformat()
                    self._changed()
            except (OSError, ValueError):
                with self.lock:
                    self.discovery[key]["retry_after"] = time.time() + FAILURE_COOLDOWN
                    self._changed()
        return bool(keys)

    def _update(self):
        try:
            try:
                refresh_catalog()
            except (OSError, ValueError):
                pass  #catalog outage keeps saved matches
            _, hosts, _ = catalog()
            order = [key for key in catalog_order(hosts) if source_names(hosts[key])]
            self._explore_recent()
            failures = 0
            with ThreadPoolExecutor(max_workers=3, thread_name_prefix="lco-host-check") as pool:
                while not self.stop.is_set():
                    with self.lock:
                        previous_update = self.updated_at
                    discovered = self._browse_archive()
                    counted = self._count_sequences(limit=4)
                    browsed = self._browse_history()
                    with self.lock:
                        remaining = self._budget()
                        now = time.time()
                        pending = [key for key in order if key not in self.entries and now >= self.retry_after.get(key, 0)]
                        pending += [key for key in order if key in self.entries and not self.entries[key].get("complete") and now >= self.retry_after.get(key, 0)]
                        expired = [key for key in order if key in self.entries and self.entries[key].get("complete")
                                   and now - self.entries[key]["checked"] >= RECHECK_SECONDS and now >= self.retry_after.get(key, 0)]
                        keys = (expired[:1] + pending)[:min(1, remaining)] or expired[:min(1, remaining)]
                        keys = list(dict.fromkeys(keys))
                    if not keys:
                        if counted or browsed or discovered:
                            continue
                        break
                    with self.lock:
                        #slow hosts must not stop indexing
                        success = self.updated_at != previous_update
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
                                #keep newer result from normal search
                                if current.get("checked", 0) > started:
                                    success = True
                                    continue
                                previous = current.get("record")
                                if previous is not None and item["record"] is not None and previous["observed_at"] > item["record"]["observed_at"]:
                                    item["record"] = previous
                                #keep known host after negative refresh
                                if item["record"] is None and previous is not None and not item["complete"]:
                                    item["record"] = previous
                                self.entries[key] = item
                                self.updated_at = datetime.now(timezone.utc).isoformat()
                                success = True
                            else:
                                #one slow host cannot stall catalog
                                self.retry_after[key] = time.time() + FAILURE_COOLDOWN
                            self._changed()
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

    def _ordered_runs(self, data):
        #caller holds the index lock
        by_id = {}
        for key, item in self.sequences.items():
            source = item.get("runs")
            cached = self.visible_sequences.get(key)
            #revalidate only when inputs change
            if not cached or cached[0] is not source or cached[1] != item["query"] or cached[2] != item["checked"] or cached[3] is not data:
                visible = [value for run in source or []
                           if (value := public_run(run, item["query"], item["checked"] or time.time())) is not None]
                cached = (source, dict(item["query"]), item["checked"], data, visible)
                self.visible_sequences[key] = cached
            for run in cached[4]:
                if run["id"] not in by_id or item["query"].get("request_id"):
                    by_id[run["id"]] = run
        self.visible_sequences = {key: value for key, value in self.visible_sequences.items() if key in self.sequences}
        return sorted(by_id.values(), key=lambda run: (run["start"], run["id"]), reverse=True)

    def listing(self, refresh=False, *, limit=None, view="datasets", status="all", search="", sort="newest", minimum_frames=5,
                maximum_frames=None, ids=None, cached_only=False, encoded=False):
        """encoded returns listing as json text"""
        if (limit is not None and not 1 <= limit <= 50000 or view not in ("datasets", "hosts", "sessions")
                or status not in ("all", "confirmed", "candidate") or sort not in ("newest", "name")
                or len(search) > 100 or minimum_frames < 5
                or ids is not None and (len(ids) > 48 or any(not re.fullmatch(r"[a-f0-9]{64}", value) for value in ids))):
            raise ValueError("Invalid LCO index filters")
        with self.lock:
            self._load()
            if self.load_error:
                raise ValueError(self.load_error)
            data, hosts, _ = catalog()
            remaining = self._budget()
            pending = any(not item["checked"] and time.time() >= item.get("retry_after", 0) for item in self.sequences.values())
            if not cached_only and self.thread is None and remaining and (refresh or pending or time.monotonic() >= self.next_refresh):
                self.error = None
                self.thread = Thread(target=self._update, name="lco-host-index", daemon=True)
                self.thread.start()
            records = [{**item["record"], "status": hosts[key]["status"],
                        "checked_at": datetime.fromtimestamp(item["checked"], timezone.utc).isoformat()}
                       for key, item in self.entries.items() if item.get("record") and key in hosts]
            records.sort(key=lambda item: (item["observed_at"], item["target"]), reverse=True)
            complete = sum(bool(item.get("complete")) for key, item in self.entries.items() if key in hosts)
            runs = self._ordered_runs(data)
            ready_hosts = len({run["host"] for run in runs})
            key = re.sub(r"[^a-z0-9]", "", search.lower())
            def matches(text, disposition):
                return (status == "all" or disposition == status) and key in re.sub(r"[^a-z0-9]", "", text.lower())
            if ids is not None:
                requested = set(ids)
                runs = [run for run in runs if run["id"] in requested]
                records = []
            elif limit is not None:
                runs = [run for run in runs if run["frames"] >= minimum_frames
                        and (maximum_frames is None or run["frames"] <= maximum_frames) and matches(
                    " ".join(str(run.get(field, "")) for field in ("host", "target", "night", "telescope")), run.get("status"))]
                records = [record for record in records if matches(record["target"], record.get("status"))]
                if sort == "name":
                    def name(value):
                        return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", value)]
                    runs.sort(key=lambda run: name(run.get("host") or run["target"]))
                    records.sort(key=lambda record: name(record["target"]))
            matching_datasets, matching_targets = len(runs), len(records)
            matching_hosts = len({run["host"] for run in runs})
            if limit is not None:
                #web service ranks sessions by history
                if view != "sessions":
                    runs = runs[:limit] if view == "datasets" else []
                records = records[:limit] if view == "hosts" else []
            listing = {"targets": records, "runs": runs if encoded else deepcopy(runs), "ready_hosts": ready_hosts,
                    "matching_datasets": matching_datasets, "matching_hosts": matching_hosts, "matching_targets": matching_targets,
                    "pending_sequences": sum(not item["checked"] for item in self.sequences.values()),
                    "excluded_sequences": sum(item.get("excluded", 0) for item in self.sequences.values()), "fetched_at": self.updated_at, "source_url": SOURCE,
                    "partial": complete < len(hosts) or bool(self.error), "stale": bool(self.error),
                    "refreshing": self.thread is not None, "checked_hosts": sum(key in hosts for key in self.entries),
                    "complete_hosts": complete, "total_hosts": len(hosts),
                    "catalog_updated_at": data["retrieved"], "request_budget_remaining": remaining,
                    "credential_configured": credentials_configured(), "request_budget_daily": daily_requests(),
                    "notice": self.error}
            return json.dumps(listing, ensure_ascii=False, allow_nan=False, separators=(",", ":")) if encoded else listing

    def search(self, **search):
        """search every saved dataset after restart"""
        clean = query(**search)
        with self.lock:
            self._load()
            if self.load_error:
                raise ValueError(self.load_error)
            self._budget()
            snapshot = self._ordered_runs(catalog()[0])
            fetched_at = self.updated_at
            key = host_key(archive_host(clean["target"]) or clean["target"])
            normalize = lru_cache(maxsize=8192)(host_key)
            exact, related = [], []
            for run in snapshot:
                names = {normalize(run[field]) for field in ("host", "target") if run.get(field)}
                if key in names:
                    exact.append(run)
                elif not exact and any(key in name for name in names):
                    related.append(run)
            runs = exact or related
            runs = [run for run in runs if (not clean["start"] or run["night"] >= clean["start"])
                    and (not clean["end"] or run["night"] <= clean["end"])
                    and all(not clean.get(field) or run["query"].get(field) == clean[field]
                            for field in ("request_id", "camera", "filter", "site", "telescope_id"))]
            page = int(clean.get("page") or "0")
            offset, size = page * 50, 50
            more = len(runs) > offset + size
            #only copy the returned page
            selected = deepcopy(runs[offset:offset + size])
        return {"runs": selected, "query": clean, "source_url": SOURCE,
                "fetched_at": fetched_at, "cached": True, "truncated": more,
                **({"next_query": {**clean, "page": str(page + 1)}} if more and page < 999 else {}),
                **({"previous_query": {**clean, "page": str(page - 1)}} if page else {})}

    def close(self):
        self.stop.set()
        thread = self.thread
        if thread is not None:
            thread.join(timeout=8)
        with self.lock:
            if self.flush_timer is not None:
                self.flush_timer.cancel()
                self.flush_timer = None
            if self.dirty:
                self._save()

    def observe(self, frames):
        #host searches add metadata for free
        with self.lock:
            self._load()
            changed = False
            for frame in frames:
                raw = {"id": frame["id"], "filename": frame["filename"], "observation_date": frame["observed_at"],
                       "public_date": "2000-01-01T00:00:00Z", "observation_day": frame["night"],
                       "target_name": frame["target"], "reduction_level": 91, "configuration_type": "EXPOSE",
                       "site_id": frame["site"], "telescope_id": frame["telescope_id"], "instrument_id": frame["camera"],
                       "primary_optical_element": frame["filter"], "exposure_time": frame["exposure"],
                       "request_id": frame.get("request")}
                record = target_record(raw)
                if record is None:
                    continue
                if self._enqueue(record, frame["site"], frame["telescope_id"]):
                    changed = True
                if self._schedule_history(record):
                    changed = True
                key = host_key(record["target"])
                current = self.entries.get(key, {}).get("record")
                if current is None or record["observed_at"] > current["observed_at"]:
                    self.entries[key] = {"record": record, "checked": time.time(), "offset": 0, "complete": True}
                    self.updated_at = datetime.now(timezone.utc).isoformat()
                    changed = True
            if changed or (self.dirty and self.flush_timer is None):
                self._changed()


recent_targets = RecentTargets()
