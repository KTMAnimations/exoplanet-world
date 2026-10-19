"""Read-only comparison of a saved EXOTIC result and NASA composite values."""
import hashlib
import json
import math
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from urllib.parse import quote

import requests

from .runner import _native_output

ARCHIVE = "https://exoplanetarchive.ipac.caltech.edu"
FIELDS = {"radiusRatio": "pl_ratror", "scaledAxis": "pl_ratdor", "inclination": "pl_orbincl",
          "period": "pl_orbper", "durationHours": "pl_trandur"}
FRESH_SECONDS = 86400
STALE_SECONDS = 30 * FRESH_SECONDS
LOCKS = [Lock() for _ in range(16)]


def planet_key(planet):
    return " ".join(planet.split()).casefold()


def finite(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def measurement(value, plus=None, minus=None, kind="published", scale=1):
    value = finite(value)
    if value is None:
        return None
    plus, minus = finite(plus), finite(minus)
    return {"value": value * scale, "plus": abs(plus) * scale if plus is not None else None,
            "minus": abs(minus) * scale if minus is not None else None, "kind": kind}


def depth(radius):
    if radius is None:
        return None
    value = radius["value"]
    # Same radius-ratio depth convention as the native EXOTIC summary.
    return measurement(100 * value ** 2,
                       200 * abs(value) * radius["plus"] if radius["plus"] is not None else None,
                       200 * abs(value) * radius["minus"] if radius["minus"] is not None else None,
                       kind="derived")


def archive_parameters(row):
    params = {key: measurement(row.get(field), row.get(field + "err1"), row.get(field + "err2"))
              if finite(row.get(field + "lim")) in (None, 0) else None for key, field in FIELDS.items()}
    params["depthPercent"] = depth(params["radiusRatio"])
    return params


def download_planet(planet):
    columns = ["pl_name", *(field + suffix for field in FIELDS.values() for suffix in ("", "err1", "err2", "lim"))]
    # TAP matches names case-sensitively unless explicitly normalized. FITS
    # headers commonly use TRES-3 instead of the archive's canonical TrES-3.
    quoted = planet_key(planet).replace("'", "''")
    query = f"select {','.join(columns)} from pscomppars where lower(pl_name)='{quoted}'"
    deadline = time.monotonic() + 16
    for attempt in range(2):
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("NASA lookup timed out")
            with requests.get(ARCHIVE + "/TAP/sync", params={"query": query, "format": "json"},
                              timeout=(min(3, remaining / 3), min(4, remaining / 3)), stream=True) as response:
                response.raise_for_status()
                chunks, size = [], 0
                for chunk in response.iter_content(65536):
                    size += len(chunk)
                    if size > 128 * 1024 or time.monotonic() > deadline:
                        raise ValueError("NASA response exceeded the lookup limit")
                    chunks.append(chunk)
                rows = json.loads(b"".join(chunks))
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError("Invalid NASA table")
            if not rows:
                return None
            if len(rows) != 1 or not isinstance(rows[0].get("pl_name"), str) or planet_key(rows[0]["pl_name"]) != planet_key(planet):
                raise ValueError("NASA returned an ambiguous or mismatched planet")
            if not set(columns).issubset(rows[0]):
                raise ValueError("NASA returned an incomplete table schema")
            # A partial catalog row is useful even when it cannot draw a full orbit.
            return rows[0]
        except (requests.RequestException, ValueError, TypeError):
            if attempt:
                raise ValueError("NASA is temporarily unavailable. Retry the lookup.") from None


def nasa_parameters(planet, refresh=False):
    token = hashlib.sha256(planet_key(planet).encode()).hexdigest()
    root = Path(os.environ.get("EXORELAY_WORK_ROOT", "/work")) / "transit-catalog-cache"
    path = root / f"{token}.json"
    with LOCKS[int(token[:4], 16) % len(LOCKS)]:
        cached = None
        try:
            if path.stat().st_size <= 128 * 1024:
                saved = json.loads(path.read_text())
                if (saved.get("version") == 1 and isinstance(saved.get("row"), dict)
                        and planet_key(saved["row"]["pl_name"]) == planet_key(planet)
                        and isinstance(saved.get("fetched"), (int, float))
                        and 0 <= time.time() - saved["fetched"] <= STALE_SECONDS):
                    cached = saved
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        if cached and time.time() - cached["fetched"] < (15 if refresh else FRESH_SECONDS):
            saved, error = cached, None
        else:
            try:
                row = download_planet(planet)
                if row is None:
                    raise LookupError(f"NASA has no published entry for {planet}.")
                saved, error = {"version": 1, "row": row, "fetched": time.time()}, None
                temporary = None
                try:
                    root.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(mode="w", dir=root, suffix=".tmp", delete=False) as file:
                        temporary = Path(file.name)
                        json.dump(saved, file, allow_nan=False)
                    temporary.replace(path)
                except (OSError, ValueError):
                    pass  # A cache write failure must not hide valid live values.
                finally:
                    if temporary is not None:
                        try:
                            temporary.unlink(missing_ok=True)
                        except OSError:
                            pass
            except (ValueError, LookupError) as exc:
                if cached is None:
                    return None, str(exc)
                saved, error = cached, "NASA could not be refreshed. Showing saved published values."
        row = saved["row"]
        return {"planetName": row["pl_name"], "parameters": archive_parameters(row),
                "fetchedAt": datetime.fromtimestamp(saved["fetched"], timezone.utc).isoformat(),
                "stale": error is not None,
                "sourceUrl": ARCHIVE + "/overview/" + quote(row["pl_name"], safe="")}, error


def saved_result(root, planet):
    """Use measured RESULTS, never pass orbital PRIORS off as fitted values."""
    report = _native_output(root / "output", "AAVSO_*.txt")
    params = _native_output(root / "output", "FinalParams_*.json", prefer_temp=True)
    headers, final = {}, {}
    try:
        if report and report.stat().st_size <= 5 * 1024 * 1024:
            for line in report.read_text(encoding="utf-8-sig").splitlines():
                if line.startswith("#") and "=" in line:
                    key, value = line[1:].split("=", 1)
                    if key in {"EXOPLANET_NAME", "PRIORS-XC", "RESULTS-XC"}:
                        headers[key] = value
        if planet_key(headers.get("EXOPLANET_NAME", "")) != planet_key(planet):
            return None
        if params and params.stat().st_size <= 128 * 1024:
            final = json.loads(params.read_text()).get("FINAL PLANETARY PARAMETERS", {})
        priors, results = (json.loads(headers.get(key, "{}")) for key in ("PRIORS-XC", "RESULTS-XC"))
        if not all(isinstance(block, dict) for block in (priors, results, final)):
            return None
        def from_report(block, key, kind, scale=1):
            item = block.get(key)
            return measurement(item.get("value"), item.get("uncertainty"), item.get("uncertainty"), kind, scale) if isinstance(item, dict) else None
        def from_final(label, scale=1):
            raw = final.get(label)
            number = r"([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)"
            match = re.match(rf"^\s*{number}\s*(?:\+/-|±)\s*{number}(?:\s|$)", raw) if isinstance(raw, str) else None
            return measurement(match[1], match[2], match[2], "fitted", scale) if match else None
        radius = from_report(results, "Rp/R*", "fitted") or from_final("Ratio of Planet to Stellar Radius (Rp/R*)")
        fitted_depth = from_final("Transit depth (Rp/Rs)^2") or depth(radius)
        if fitted_depth:
            fitted_depth["kind"] = "derived"
        duration = from_report(results, "Duration", "derived", 24) or from_final("Transit Duration (day)", 24)
        if duration:
            duration["kind"] = "derived"
        values = {"radiusRatio": radius, "depthPercent": fitted_depth,
                  "inclination": from_report(results, "inc", "fitted") or from_final("Orbital Inclination (inc)"),
                  "scaledAxis": from_report(priors, "a/R*", "fixed"), "period": from_report(priors, "Period", "fixed"),
                  "durationHours": duration}
        return {"planetName": headers["EXOPLANET_NAME"], "parameters": values} if any(values.values()) else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None
