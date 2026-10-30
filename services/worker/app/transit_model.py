"""Read-only comparison of a saved EXOTIC result and NASA composite values."""
import csv
import hashlib
import io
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
from astropy.constants import au, R_sun

from .runner import _native_output
from .catalog_targets import planet_catalog_key, resolve_planet_coordinates

ARCHIVE = "https://exoplanetarchive.ipac.caltech.edu"
FIELDS = {"radiusRatio": "pl_ratror", "scaledAxis": "pl_ratdor", "inclination": "pl_orbincl",
          "period": "pl_orbper", "durationHours": "pl_trandur"}
EXTRA_COLUMNS = ['pl_orbsmax', 'pl_orbsmaxlim', 'st_rad', 'st_radlim',
                 'pl_orbsmax_reflink', 'st_rad_reflink', 'pl_ratror_reflink', 'pl_orbincl_reflink']
FRESH_SECONDS = 86400
STALE_SECONDS = 30 * FRESH_SECONDS
LOCKS = [Lock() for _ in range(16)]


def planet_key(planet):
    return planet_catalog_key(planet)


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
    if params['scaledAxis'] is None and finite(row.get('pl_ratdorlim')) in (None, 0):
        axis, radius = finite(row.get('pl_orbsmax')), finite(row.get('st_rad'))
        fields = ['pl_orbsmax', 'st_rad'] + [FIELDS[key] for key in ('radiusRatio', 'inclination') if params[key] is not None]
        references = [row.get(field + '_reflink', '').strip() if isinstance(row.get(field + '_reflink'), str) else '' for field in fields]
        compatible = all(references) and len(set(references)) == 1
        if (axis is not None and radius is not None and axis > 0 and radius > 0 and compatible
                and all(finite(row.get(field + 'lim')) in (None, 0) for field in ('pl_orbsmax', 'st_rad'))):
            # Do not assume independent errors for measurements from one fit.
            # Without covariance, report the central ratio without an uncertainty.
            derived = measurement(axis / radius * (au / R_sun).value, kind='derived')
            if derived is not None:
                params['scaledAxis'] = {**derived, 'derivedFrom': ['pl_orbsmax', 'st_rad']}
    params["depthPercent"] = depth(params["radiusRatio"])
    return params


def download_planet(planet, _deadline=None):
    columns = ["pl_name", *(field + suffix for field in FIELDS.values() for suffix in ("", "err1", "err2", "lim")), *EXTRA_COLUMNS]
    # Match formatting variants, then require a unique row with the stricter
    # identity key (which retains planet suffixes and signed coordinates).
    quoted = planet_key(planet).replace("−", "").replace("'", "''")
    query = f"select {','.join(columns)} from pscomppars where lower(replace(replace(replace(pl_name,'-',''),' ',''),'_',''))='{quoted}'"
    deadline = _deadline if _deadline is not None else time.monotonic() + 16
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
                identity = resolve_planet_coordinates(planet, timeout_seconds=max(.1, deadline - time.monotonic()))
                if identity and planet_key(identity["planet_name"]) != planet_key(planet):
                    return download_planet(identity["planet_name"], _deadline=deadline)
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
    root = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "/work"))) / "transit-catalog-cache"
    path = root / f"{token}.json"
    with LOCKS[int(token[:4], 16) % len(LOCKS)]:
        cached = None
        try:
            if path.stat().st_size <= 128 * 1024:
                saved = json.loads(path.read_text())
                if (saved.get("version") in (1, 2, 3) and isinstance(saved.get("row"), dict)
                        and (planet_key(saved["row"]["pl_name"]) == planet_key(planet)
                             or saved.get("version") in (2, 3) and saved.get("requested_key") == planet_key(planet))
                        and isinstance(saved.get("fetched"), (int, float))
                        and 0 <= time.time() - saved["fetched"] <= STALE_SECONDS):
                    cached = saved
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        if cached and cached.get('version') == 3 and time.time() - cached["fetched"] < (15 if refresh else FRESH_SECONDS):
            saved, error = cached, None
        else:
            try:
                row = download_planet(planet)
                if row is None:
                    raise LookupError(f"NASA has no published entry for {planet}.")
                saved, error = {"version": 3, "requested_key": planet_key(planet), "row": row, "fetched": time.time()}, None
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


def matches_saved_planet(root, reported, requested):
    if planet_key(reported) == planet_key(requested):
        return True
    try:
        path = root / "planet-identity.json"
        if path.stat().st_size > 16 * 1024:
            return False
        identity = json.loads(path.read_text())
        return (identity.get("version") == 1 and identity.get("source") == "NASA Exoplanet Archive"
                and planet_key(identity["planet_name"]) == planet_key(reported)
                and planet_key(identity["requested_name"]) == planet_key(requested))
    except (OSError, ValueError, TypeError, KeyError):
        return False


def saved_curve(root, planet):
    path = _native_output(root / "output", "FinalLightCurve_*.csv", prefer_temp=True)
    try:
        if path is None or path.stat().st_size > 5 * 1024 * 1024:
            return None
        return curve_from_text(path.read_text(encoding="utf-8-sig"), planet,
                               lambda reported, requested: matches_saved_planet(root, reported, requested))
    except (OSError, ValueError):
        return None


def curve_from_text(text, planet, matches=None):
    """Read the native Model column without exposing the input observations."""
    matches = matches or (lambda reported, requested: planet_key(reported) == planet_key(requested))
    try:
        if not text or len(text.encode("utf-8")) > 5 * 1024 * 1024:
            return None
        with io.StringIO(text.lstrip("\ufeff")) as file:
            title, header = file.readline().strip(), file.readline().strip()
            prefix = "# FINAL TIMESERIES OF "
            if not title.startswith(prefix) or not matches(title[len(prefix):], planet):
                return None
            if [item.strip() for item in header.lstrip("#").split(",")] != ["BJD_TDB", "Orbital Phase", "Flux", "Uncertainty", "Model", "Airmass"]:
                return None
            points = {}
            for index, row in enumerate(csv.reader(file)):
                if index >= 20000 or len(row) != 6:
                    return None
                phase, flux = finite(row[1]), finite(row[4])
                if phase is None or flux is None or not -.5 <= phase <= .5 or not 0 <= flux <= 1.0000001:
                    return None
                points[phase] = {"phase": phase, "flux": min(1, flux)}
        curve = [points[key] for key in sorted(points)]
        # Preserve the whole saved model; refuse exceptionally large series
        # rather than silently reducing the resolution of ingress/egress.
        return curve if 2 <= len(curve) <= 20000 else None
    except (OSError, ValueError, csv.Error):
        return None


def saved_result(root, planet):
    report = _native_output(root / "output", "AAVSO_*.txt")
    params = _native_output(root / "output", "FinalParams_*.json", prefer_temp=True)
    try:
        report_text = report.read_text(encoding="utf-8-sig") if report and report.stat().st_size <= 5 * 1024 * 1024 else ""
        params_text = params.read_text() if params and params.stat().st_size <= 128 * 1024 else None
        return report_result(report_text, params_text, planet, saved_curve(root, planet),
                             lambda reported, requested: matches_saved_planet(root, reported, requested))
    except (OSError, ValueError):
        return None


def report_result(report_text, params_text, planet, curve=None, matches=None):
    """Use measured RESULTS, never pass orbital PRIORS off as fitted values.

    The public gallery uses this same allowlisted parser on verified scientific
    attachments, including historic AAVSO exports which have no local job.
    """
    matches = matches or (lambda reported, requested: planet_key(reported) == planet_key(requested))
    headers, final = {}, {}
    try:
        if len(report_text.encode("utf-8")) > 5 * 1024 * 1024 or (params_text and len(params_text.encode("utf-8")) > 128 * 1024):
            return None
        for line in report_text.lstrip("\ufeff").splitlines():
            if line.startswith("#") and "=" in line:
                key, value = line[1:].split("=", 1)
                if key in {"EXOPLANET_NAME", "FILTER", "PRIORS-XC", "RESULTS-XC"}:
                    headers[key] = value
        if not matches(headers.get("EXOPLANET_NAME", ""), planet):
            return None
        if params_text:
            final = json.loads(params_text).get("FINAL PLANETARY PARAMETERS", {})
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
        coefficients = [finite(priors.get(key, {}).get("value")) if isinstance(priors.get(key), dict) else None
                        for key in ("u0", "u1", "u2", "u3")]
        limb_darkening = {"law": "claret", "coefficients": coefficients, "filter": headers.get("FILTER")} if all(value is not None for value in coefficients) else None
        return {"planetName": headers["EXOPLANET_NAME"], "parameters": values,
                "curve": curve, "limbDarkening": limb_darkening} if any(values.values()) else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None
