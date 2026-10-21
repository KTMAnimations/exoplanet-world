"""Browse public LCO observations of catalogued transiting-planet hosts.

This is a bounded discovery list across common host-name families, not an
exhaustive archive search or evidence that a transit occurs in a given night.
Only metadata is read. Selecting a row uses the normal complete-sequence lookup.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
from threading import Lock
import time

from .lco import api_json, frame_record, query, target_key, SOURCE

# Shared hourly caching keeps discovery below LCO's anonymous API allowance.
FAMILIES = ("WASP", "HAT", "TrES", "KELT", "Qatar", "CoRoT", "K2-", "Kepler",
            "TOI", "GJ", "LHS", "189733", "209458")


@lru_cache(maxsize=1)
def transiting_hosts():
    catalog = json.loads(Path(__file__).with_name("nasa-transiting-hosts.json").read_text())
    return {target_key(name): name for name in catalog["hosts"]}


def target_record(raw):
    try:
        host = transiting_hosts().get(target_key(raw["target_name"]))
        if not host:
            return None
        search = query(raw["target_name"])
        frame = frame_record(raw, search)
        if frame is None:
            return None
        # Open the host's available nights, not just its newest exposure: a
        # recent single image may not be a useful transit time series.
        browse = query(search["target"], page="0")
        return {"target": host, "night": frame["night"], "observed_at": frame["observed_at"],
                "telescope": frame["telescope"], "camera": frame["camera"], "filter": frame["filter"],
                "exposure": frame["exposure"], "query": browse}
    except (ValueError, TypeError, KeyError):
        return None


def family_targets(family):
    payload = api_json(params={"target_name": family, "reduction_level": 91,
                       "configuration_type": "EXPOSE", "public": "true", "limit": 100,
                       "ordering": "-observation_date", "pagination_style": "cursor"},
                       timeout=(3, 6), attempts=1)
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("LCO returned an unreadable target list.")
    return [target for raw in payload["results"] if isinstance(raw, dict)
            and (target := target_record(raw)) is not None]


class RecentTargets:
    def __init__(self):
        self.lock = Lock()
        self.cached = None
        self.saved_at = 0
        self.next_refresh = 0

    def listing(self):
        with self.lock:
            now = time.monotonic()
            if now < self.next_refresh:
                if self.cached is not None and now - self.saved_at < 24 * 3600:
                    return self.cached
                raise ValueError("Could not load recent LCO hosts. You can still search by name.")
            targets, failures = {}, 0
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="lco-discovery") as pool:
                futures = [pool.submit(family_targets, family) for family in FAMILIES]
                for future in futures:
                    try:
                        for target in future.result():
                            key = target_key(target["target"])
                            if key not in targets or target["observed_at"] > targets[key]["observed_at"]:
                                targets[key] = target
                    except (ValueError, OSError):
                        failures += 1
            if failures == len(FAMILIES):
                self.next_refresh = time.monotonic() + 300
                if self.cached is not None and now - self.saved_at < 24 * 3600:
                    self.cached = {**self.cached, "stale": True, "partial": True}
                    return self.cached
                raise ValueError("Could not load recent LCO hosts. You can still search by name.")
            self.cached = {"targets": sorted(targets.values(), key=lambda item: item["observed_at"], reverse=True)[:32],
                           "fetched_at": datetime.now(timezone.utc).isoformat(), "source_url": SOURCE,
                           "partial": bool(failures), "stale": False}
            self.saved_at = time.monotonic()
            self.next_refresh = self.saved_at + 3600
            return self.cached


recent_targets = RecentTargets()
