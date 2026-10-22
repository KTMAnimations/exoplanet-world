"""Transiting planet hosts and TESS candidates for public LCO metadata indexing."""
from collections import defaultdict
from datetime import datetime, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import urllib.parse
import urllib.request

from .catalog_targets import planet_host
from .lco import query, target_key

CATALOG_VERSION = 2  # Earlier snapshots included non-transiting confirmed hosts.
QUERIES = {"confirmed": "select pl_name,hostname,tic_id,tran_flag from pscomppars",
           "toi": "select toi,toipfx,tid,tfopwg_disp from toi"}


def catalog_path():
    return Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "runtime/work"))) / "lco-host-catalog.json"


def host_key(name):
    return target_key(planet_host(name) or name)


def build_catalog(confirmed, tois):
    hosts, tics = {}, defaultdict(set)
    for row in confirmed:
        if row.get("tran_flag") not in (0, 1):
            raise ValueError("Incomplete NASA transit classification")
        if row["tran_flag"] != 1:
            continue
        name = row.get("hostname")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Incomplete NASA host table")
        name = name.strip()
        key = host_key(name)
        entry = hosts.setdefault(key, {"name": name, "status": "confirmed", "aliases": set()})
        entry["aliases"].add(name)
        if isinstance(row.get("pl_name"), str):
            entry["aliases"].add(row["pl_name"])
        tic = str(row.get("tic_id") or "").strip()
        if re.fullmatch(r"TIC \d+", tic):
            tics[tic].add(key)
            entry["aliases"].add(tic)
    # A TIC association must identify one host; never merge an ambiguous system.
    for row in tois:
        disposition = str(row.get("tfopwg_disp") or "").upper()
        if disposition not in {"PC", "APC", "CP", "KP"}:
            continue
        prefix, planet, tid = str(row.get("toipfx") or ""), str(row.get("toi") or ""), str(row.get("tid") or "")
        if not re.fullmatch(r"\d+", prefix) or not re.fullmatch(r"\d+\.\d{2}", planet) or not re.fullmatch(r"\d+", tid):
            raise ValueError("Incomplete NASA TOI identity")
        name, tic = f"TOI-{prefix}", f"TIC {tid}"
        associated = tics.get(tic, set())
        key = next(iter(associated)) if len(associated) == 1 else host_key(name)
        entry = hosts.setdefault(key, {"name": name, "status": "candidate", "aliases": set()})
        if disposition in {"CP", "KP"}:
            entry["status"] = "confirmed"
        entry["aliases"].update({name, f"TOI-{planet}", tic})
    return [{**entry, "aliases": sorted(entry["aliases"])} for entry in sorted(hosts.values(), key=lambda item: item["name"].casefold())]


@lru_cache(maxsize=1)
def catalog():
    data = json.loads(Path(__file__).with_name("lco-hosts.json").read_text())
    try:
        path = catalog_path()
        if path.stat().st_size <= 8 * 1024 * 1024:
            saved = json.loads(path.read_text())
            if saved.get("version") == CATALOG_VERSION and saved.get("retrieved", "") >= data["retrieved"] and isinstance(saved.get("hosts"), list) and saved["hosts"] and all(
                    isinstance(entry, dict) and isinstance(entry.get("name"), str)
                    and entry.get("status") in {"confirmed", "candidate"}
                    and isinstance(entry.get("aliases"), list) and all(isinstance(alias, str) for alias in entry["aliases"])
                    for entry in saved["hosts"]):
                data = saved
    except (OSError, ValueError, TypeError):
        pass
    hosts = {host_key(entry["name"]): entry for entry in data["hosts"]}
    aliases = defaultdict(set)
    for key, entry in hosts.items():
        for name in entry["aliases"]:
            aliases[host_key(name)].add(key)
    return data, hosts, {alias: next(iter(keys)) for alias, keys in aliases.items() if len(keys) == 1}


def archive_host(name):
    """Resolve a source OBJECT label, including LCO's combined TIC/TOI labels.

    Both identifiers in a combined label must independently identify the same
    NASA host. Never extract an arbitrary substring or ignore a disagreement.
    The original label is still used to select and validate the source files.
    """
    if not isinstance(name, str):
        return None
    _, _, aliases = catalog()
    direct = aliases.get(host_key(name))
    if direct is not None:
        return direct
    tic = r"TIC[ _-]*(\d+)(?:\.\d{2})?"
    toi = r"TOI[ _-]*(\d+(?:\.\d{2})?)"
    combined = re.fullmatch(tic + r"\s*\(\s*" + toi + r"\s*\)", name.strip(), re.I)
    reverse = re.fullmatch(toi + r"\s*\(\s*" + tic + r"\s*\)", name.strip(), re.I)
    if combined or reverse:
        tid, number = combined.groups() if combined else tuple(reversed(reverse.groups()))
        keys = [aliases.get(host_key(value)) for value in (f"TIC {tid}", f"TOI-{number}")]
        return keys[0] if keys[0] is not None and keys[0] == keys[1] else None
    # Some OBJECT labels give the TIC's candidate suffix without a TOI label.
    single = re.fullmatch(tic, name.strip(), re.I)
    return aliases.get(host_key(f"TIC {single[1]}")) if single else None


def refresh_catalog():
    """Update public identity/disposition metadata daily; preserve a good snapshot on failure."""
    today = datetime.now(timezone.utc).date().isoformat()
    if catalog()[0]["retrieved"] >= today:
        return
    tables = {}
    for key, sql in QUERIES.items():
        url = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync?" + urllib.parse.urlencode({"query": sql, "format": "json"})
        with urllib.request.urlopen(url, timeout=12) as response:
            tables[key] = json.loads(response.read(8 * 1024 * 1024))
        if not isinstance(tables[key], list) or len(tables[key]) < 5000:
            raise ValueError("NASA returned an incomplete host catalog")
    data = {"version": CATALOG_VERSION, "retrieved": today, "source": "https://exoplanetarchive.ipac.caltech.edu/TAP/sync",
            "queries": QUERIES, "hosts": build_catalog(tables["confirmed"], tables["toi"])}
    path = catalog_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    temporary.replace(path)
    catalog.cache_clear()


def source_names(entry):
    """Exact names plus safe formatting variants; preserve signed coordinates."""
    names = [entry["name"], *entry["aliases"]]
    result = []
    for name in names:
        for variant in (name, re.sub(r" (?=[b-z]$)", "", name), name.replace("-", "").replace(" ", "")):
            if host_key(variant) != host_key(name):
                continue
            try:
                # The source lookup uses the exact original OBJECT value.
                query(variant)
            except ValueError:
                continue
            if variant not in result:
                result.append(variant)
    return result
