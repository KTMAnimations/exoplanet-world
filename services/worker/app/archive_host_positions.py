"""Sky positions (ICRS degrees) for the transiting-host catalogue, for archive cone searches.

The shared host catalogue (lco_host_catalog) holds names only. NASA's Exoplanet
Archive gives decimal-degree ra/dec for every confirmed host (pscomppars) and
TESS object of interest (toi). Positions are matched to catalogue hosts through
the catalogue's own alias table, so every key here is a catalogue key.
"""
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import os
from pathlib import Path
from threading import Lock
import urllib.parse
import urllib.request

from .lco_host_catalog import catalog, host_key

VERSION = 1
SOURCE = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
QUERIES = {"confirmed": "select hostname,ra,dec from pscomppars where tran_flag=1",
           "toi": "select toi,toipfx,tid,tfopwg_disp,ra,dec from toi"}
MINIMUM_ROWS = {"confirmed": 1000, "toi": 2000}
REFRESH = timedelta(days=7)
# Rows of one host disagreeing by more than this are not trusted for a 3 arcmin search box.
AGREEMENT_DEG = 2 / 60
_cache = {"stamp": None, "positions": None}
_lock = Lock()


def positions_path():
    return Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "runtime/work"))) / "archive-host-positions.json"


def fetch_table(sql, opener=urllib.request.urlopen):
    url = SOURCE + "?" + urllib.parse.urlencode({"query": sql, "format": "json"})
    with opener(url, timeout=30) as response:
        return json.loads(response.read(16 * 1024 * 1024))


def coordinate(row):
    try:
        ra, dec = float(row["ra"]), float(row["dec"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (math.isfinite(ra) and math.isfinite(dec) and 0 <= ra < 360 and -90 <= dec <= 90):
        return None
    return ra, dec


def separation(a, b):
    ra1, dec1, ra2, dec2 = map(math.radians, (*a, *b))
    value = math.sin(dec1) * math.sin(dec2) + math.cos(dec1) * math.cos(dec2) * math.cos(ra1 - ra2)
    return math.degrees(math.acos(max(-1., min(1., value))))


def build_positions(confirmed, tois, aliases):
    """Map catalogue host keys to (ra, dec). Confirmed-host rows take precedence over TOI rows."""
    found, conflicts = {}, set()

    def add(names, position, table):
        keys = {aliases.get(host_key(name)) for name in names} - {None}
        if len(keys) != 1:
            return  # Unknown or ambiguous label: never guess a host.
        key = keys.pop()
        previous = found.get(key)
        if previous is None:
            found[key] = (position, table)
        elif previous[1] == table and separation(previous[0], position) > AGREEMENT_DEG:
            conflicts.add(key)

    for row in confirmed:
        name, position = row.get("hostname"), coordinate(row)
        if isinstance(name, str) and name.strip() and position:
            add([name.strip()], position, "confirmed")
    for row in tois:
        if str(row.get("tfopwg_disp") or "").upper() not in {"PC", "APC", "CP", "KP"}:
            continue
        prefix, tid, position = str(row.get("toipfx") or ""), str(row.get("tid") or ""), coordinate(row)
        if prefix.isdigit() and tid.isdigit() and position:
            # A TIC already merged into a confirmed host resolves to that host's key.
            add([f"TOI-{prefix}", f"TIC {tid}"], position, "toi")
    return {key: [round(position[0], 7), round(position[1], 7)] for key, (position, _) in found.items() if key not in conflicts}


def refresh_positions(fetch=fetch_table, now=None):
    """Fetch once a week; on any failure keep the saved copy and return False."""
    now = now or datetime.now(timezone.utc)
    path = positions_path()
    try:
        saved = json.loads(path.read_text()) if path.is_file() and path.stat().st_size <= 8 * 1024**2 else None
    except (OSError, ValueError):
        saved = None
    if saved and saved.get("version") == VERSION and saved.get("retrieved", "") > (now - REFRESH).isoformat():
        return False
    try:
        tables = {}
        for name, sql in QUERIES.items():
            tables[name] = fetch(sql)
            if not isinstance(tables[name], list) or len(tables[name]) < MINIMUM_ROWS[name]:
                raise ValueError("NASA returned an incomplete coordinate table")
        positions = build_positions(tables["confirmed"], tables["toi"], catalog()[2])
        if len(positions) < 1000:
            raise ValueError("NASA coordinates matched too few catalogue hosts")
    except Exception:
        logging.getLogger(__name__).exception("Host positions refresh failed; keeping the saved copy")
        return False
    data = {"version": VERSION, "retrieved": now.isoformat(), "source": SOURCE, "queries": QUERIES, "positions": positions}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, separators=(",", ":")))
    temporary.replace(path)
    return True


def positions():
    """{catalogue host key: (ra, dec)} from the saved copy; empty until the first successful fetch."""
    path = positions_path()
    try:
        info = path.stat()
        stamp = (info.st_mtime_ns, info.st_size)
    except OSError:
        return {}
    with _lock:
        if _cache["stamp"] != stamp:
            try:
                data = json.loads(path.read_text()) if info.st_size <= 8 * 1024**2 else {}
                values = data.get("positions") if data.get("version") == VERSION else None
                result = {key: (float(value[0]), float(value[1])) for key, value in (values or {}).items()
                          if isinstance(value, list) and len(value) == 2 and coordinate({"ra": value[0], "dec": value[1]})}
            except (OSError, ValueError, TypeError):
                result = {}
            _cache.update(stamp=stamp, positions=result)
        return _cache["positions"]


def position(key):
    return positions().get(key)
