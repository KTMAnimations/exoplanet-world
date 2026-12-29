"""Independent near-infrared variability check for a selected Roman source."""

from __future__ import annotations

import csv
import io
import math
import re
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from urllib.parse import urlencode

import erfa
import numpy as np
from astropy.timeseries import LombScargle
from scipy.optimize import minimize_scalar
from scipy.signal import find_peaks

from .catalog_sources import Query, _ESO, number, resolve
from .catalogs import _HOST_RADIUS, _locate, _position
from .models import Source, json_safe

_COLUMNS = (
    "sourceid,catid,mjdobs,filter,seeing,mag,emag,phot_flag,cnf_ctr,chi,"
    "objtype,ext,ast_res_chisq,ambiguous_match"
)
_LIMIT = 4096
_REFERENCE = "https://www.eso.org/qi/catalog/show/429"
_MIN_FREQ, _MAX_FREQ = 0.2, 24.0
_MIN_NIGHTS = 20
_MIN_SPAN = 10.0
_FAP_LIMIT = 0.01
_SIDEREAL = 1.00273790935


def _parse_epochs(identifier: str, body: bytes) -> tuple[list[dict], int]:
    reader = csv.reader(io.StringIO(body.decode("utf-8-sig")), strict=True)
    columns = _COLUMNS.split(",")
    if [x.lower().strip() for x in next(reader, [])] != columns:
        raise ValueError("Unexpected VIRAC2 epoch columns")
    rows = []
    for line in reader:
        if not line:
            continue
        if len(line) != len(columns) or line[0].strip() != identifier:
            raise ValueError(
                "VIRAC2 epoch response has an unexpected source or row length"
            )
        if len(rows) == _LIMIT:
            return rows, len(rows) + 1
        raw = dict(zip(columns, (value.strip() for value in line)))
        record = {}
        for key, value in raw.items():
            if key in ("sourceid", "catid", "filter"):
                record[key] = value
            elif key == "ambiguous_match" and value.lower() in (
                "true",
                "false",
                "t",
                "f",
            ):
                record[key] = int(value.lower() in ("true", "t"))
            else:
                record[key] = number(value)
        rows.append(record)
    return rows, len(rows)


def _epoch_query(identifier: str) -> Query:
    if not re.fullmatch(r"[1-9][0-9]{0,18}", identifier) or int(identifier) >= 2**63:
        raise ValueError("Invalid VIRAC2 source ID")
    adql = (
        f"SELECT TOP {_LIMIT + 1} {_COLUMNS} FROM safcat.VVVX_VIRAC_V2_LC "
        f"WHERE sourceid={identifier}"
    )
    return Query(
        "ESO VIRAC2 epochs",
        _ESO,
        {"query": adql, "format": "csv", "lang": "ADQL", "request": "doQuery"},
        _COLUMNS,
        reference=_REFERENCE,
        row_limit=_LIMIT,
        parser=partial(_parse_epochs, identifier),
    )


def _counterparts(source: Source, catalogs: dict) -> tuple[list, list]:
    """Use the same astrometry and epoch as the position check, including paired Gaia records."""
    target = catalogs["target"]
    year = number(target.get("comparison_jyear", target.get("observed_jyear")))
    if source.ra_deg is None or year is None:
        raise ValueError("Missing position or comparison epoch")
    center = _position(
        dict(source.metadata, ra_deg=source.ra_deg, dec_deg=source.dec_deg), year
    )
    coords = (*center[:2], target["ra_deg"], target["dec_deg"])
    if math.degrees(erfa.seps(*map(math.radians, coords))) * 3600 > 0.001:
        raise ValueError("Position belongs to another source")
    candidates = {}
    blends = []
    host = catalogs.get("host") or {}
    for record in [host, *catalogs.get("neighbors", [])]:
        if not record.get("catalog"):
            continue
        if record.get("separation_arcsec", math.inf) <= 1.5:
            blends.append(
                {k: record.get(k) for k in ("name", "catalog", "separation_arcsec")}
            )
        row = (
            record
            if record["catalog"] == "ESO VIRAC2"
            else record.get("virac2_counterpart")
        )
        if not row or row.get("catalog") != "ESO VIRAC2":
            continue
        sid = row["source_id"]
        if not isinstance(sid, str):
            raise ValueError("Expected a text source ID")
        candidate = _locate(row, center, year)
        if abs(candidate["separation_arcsec"] - row["separation_arcsec"]) > 0.001:
            raise ValueError("Inconsistent VIRAC2 association")
        if sid in candidates and candidates[sid] != candidate:
            raise ValueError("Conflicting VIRAC2 records")
        candidates[sid] = candidate
    return sorted(candidates.values(), key=lambda c: c["separation_arcsec"]), blends


def _reduce(rows: list[dict], identifier: str) -> tuple[np.ndarray, np.ndarray, dict]:
    excluded = dict(other_filter=0, missing=0, flagged=0, duplicate=0)
    unique = {}
    for row in rows:
        if row.get("sourceid") != identifier:
            raise ValueError("Unexpected source ID in historical evidence")
        if row["filter"] != "Ks":
            excluded["other_filter"] += 1
            continue
        if row["phot_flag"] != 0 or row["ambiguous_match"] != 0:
            excluded["flagged"] += 1
            continue
        t, mag, error = (row[k] for k in ("mjdobs", "mag", "emag"))
        if (
            not row["catid"]
            or t is None
            or mag is None
            or error is None
            or not 50000 < t < 70000
            or not -20 < mag < 50
            or not 0 < error < 10
        ):
            excluded["missing"] += 1
            continue
        if row["catid"] in unique:
            if unique[row["catid"]] != (t, mag, error):
                raise ValueError("Conflicting measurements in a single VIRAC2 exposure")
            excluded["duplicate"] += 1
            continue
        unique[row["catid"]] = (t, mag, error)
    data = np.asarray(sorted(unique.values()), dtype=float).reshape(-1, 3)
    if not len(data):
        return data, data, dict(samples=0, groups=0, excluded=excluded)
    t, mag, err = data.T
    # Noon-to-noon MJD intervals keep the local Paranal night together.
    dates = np.floor(t - 0.5)
    nightly = []
    for day in np.unique(dates):
        use = dates == day
        weight = err[use] ** -2
        nightly.append(
            [
                np.average(t[use], weights=weight),
                np.average(mag[use], weights=weight),
                max(weight.sum() ** -0.5, np.std(mag[use]) / np.sqrt(use.sum())),
            ]
        )
    nightly = np.asarray(nightly)
    return (
        data,
        nightly,
        dict(
            samples=len(t),
            groups=len(nightly),
            span_days=float(np.ptp(t)),
            start_mjd=t[0],
            end_mjd=t[-1],
            excluded=excluded,
            median_mag=float(np.median(mag)),
            median_error_mag=float(np.median(err)),
            scatter_mag=float(np.std(mag)),
            median_gap_days=float(np.median(np.diff(nightly[:, 0])))
            if len(nightly) > 1
            else None,
        ),
    )


def _nightly(rows: list[dict], identifier: str) -> tuple[np.ndarray, dict]:
    _, nightly, stats = _reduce(rows, identifier)
    return nightly, stats


def history_series(history: dict) -> dict[str, np.ndarray]:
    """Recover exactly the accepted measurement and nightly vectors for evidence plots."""
    snapshot = history.get("snapshot") or {}
    rows = snapshot.get("rows") or []
    if snapshot.get("truncated"):
        rows = []
    try:
        raw, nightly, _ = _reduce(rows, history.get("source_id"))
    except (TypeError, KeyError, AttributeError) as exc:
        raise ValueError("Invalid VIRAC2 measurement rows") from exc
    return {
        prefix + key: data[:, i]
        for prefix, data in (("", raw), ("grouped_", nightly))
        for i, key in enumerate(("time_mjd", "mag", "error_mag"))
    }


def _press_gain(time, mag, err, frequency):
    """Leave-one-night-out squared prediction error improvement at a fixed, fitted frequency."""
    phase = time * (2 * np.pi * frequency)
    design = (
        np.column_stack([np.ones(len(time)), np.cos(phase), np.sin(phase)])
        / err[:, None]
    )
    y = mag / err

    def press(matrix):
        q, r = np.linalg.qr(matrix, mode="reduced")
        if np.linalg.cond(r) > 1e8:
            return math.inf
        residual = y - q @ (q.T @ y)
        influence = 1 - (q**2).sum(axis=1)
        if np.min(influence) < 1e-8:
            return math.inf
        return np.sum((residual / influence) ** 2)

    null = press(design[:, :1])
    score = press(design)
    return 1 - score / null if null > 0 and np.isfinite(score + null) else None


def _periods(nightly: np.ndarray) -> dict:
    t, mag, err = nightly.T
    t = t - t[0]
    weights = err**-2
    weights /= np.sum(weights)
    baseline = float(np.ptp(t))
    periodogram = LombScargle(t, mag, err, fit_mean=True, center_data=True)
    # VIRAC2 spans 2010-19. Cap the grid even on damaged local inputs.
    count = min(600_001, math.ceil(6 * baseline * (_MAX_FREQ - _MIN_FREQ)) + 1)
    grid = np.linspace(_MIN_FREQ, _MAX_FREQ, count)
    power = periodogram.power(grid, method="fast", assume_regular_frequency=True)
    indices = find_peaks(np.where(np.isfinite(power), power, -np.inf))[0]
    if not len(indices):
        return {}

    def window(f):
        return float(abs(np.dot(weights, np.exp(2j * np.pi * f * t))) ** 2)

    def exact(f):
        return float(periodogram.power(f, method="cython"))

    def describe(f):
        return dict(
            frequency_per_day=f,
            period_hours=24 / f,
            power=exact(f),
            window_power=window(f),
        )

    candidates = []
    for i in indices[np.argsort(power[indices])[-64:][::-1]]:
        if any(
            abs(grid[i] - p["frequency_per_day"]) < 2 / baseline for p in candidates
        ):
            continue
        solution = minimize_scalar(
            lambda f: -exact(f),
            bounds=(grid[i - 1], grid[i + 1]),
            method="bounded",
            options={"xatol": 1e-10},
        )
        if solution.success and 0 < -solution.fun <= 1 + 1e-9:
            candidates.append(describe(float(solution.x)))
        if len(candidates) >= 8:
            break
    if not candidates:
        return {}
    peaks = sorted(candidates, key=lambda p: -p["power"])[:5]
    best = peaks[0]
    f0 = best["frequency_per_day"]
    aliases = []
    for kind, f in (
        ("half_period", 2 * f0),
        ("double_period", f0 / 2),
        ("solar_day_lower", abs(f0 - 1)),
        ("solar_day_upper", f0 + 1),
        ("sidereal_day_lower", abs(f0 - _SIDEREAL)),
        ("sidereal_day_upper", f0 + _SIDEREAL),
        ("year_lower", abs(f0 - 1 / 365.25)),
        ("year_upper", f0 + 1 / 365.25),
    ):
        if _MIN_FREQ <= f <= _MAX_FREQ:
            aliases.append(
                dict(describe(f), kind=kind, offset_window_power=window(f - f0))
            )
    # This approximate FAP concerns the largest power across the grouped frequency scan.
    # Near-perfect simulations can reach power=1 within floating-point error.
    z = min(best["power"], 1 - 1e-12)
    with np.errstate(over="ignore", invalid="ignore", divide="ignore", under="ignore"):
        fap = float(
            periodogram.false_alarm_probability(
                z,
                method="baluev",
                minimum_frequency=_MIN_FREQ,
                maximum_frequency=_MAX_FREQ,
            )
        )
    model = periodogram.model_parameters(f0)
    return dict(
        period_days=1 / f0,
        period_hours=24 / f0,
        grouped_fap=fap if 0 <= fap <= 1 else None,
        grid_size=count,
        frequency_resolution_per_day=1 / baseline,
        peaks=peaks,
        aliases=aliases,
        semiamplitude_mag=float(np.hypot(*model[-2:])),
        loo_prediction_gain=_press_gain(t, mag, err, f0),
        window_power=dict(
            solar_day=window(1), sidereal_day=window(_SIDEREAL), year=window(1 / 365.25)
        ),
    )


def _known_periods(result: dict, catalogs: dict) -> list[dict]:
    """Spatial and frequency screen. No phase extrapolation across time conventions."""
    matches = []
    for report in catalogs.get("matches", []):
        period = report.get("period_days")
        if not period or period <= 0 or report.get("separation_arcsec", math.inf) > 1:
            continue
        for ratio, label in (
            (1, "same_period"),
            (0.5, "half_period"),
            (2, "double_period"),
        ):
            delta = result["period_days"] - period * ratio
            df = abs(1 / result["period_days"] - 1 / (period * ratio))
            if (
                abs(delta) / (period * ratio) <= 0.001
                and df <= result["frequency_resolution_per_day"]
            ):
                matches.append(
                    dict(
                        catalog=report["catalog"],
                        name=report["name"],
                        classification=report["classification"],
                        relation=label,
                        separation_arcsec=report["separation_arcsec"],
                        catalog_period_days=period,
                        delta_seconds=delta * 86400,
                        frequency_difference_per_day=df,
                        object_url=report.get("object_url"),
                    )
                )
    return matches


def check_history(
    source: Source,
    catalogs: dict,
    *,
    cache_dir: Path | None = None,
    online: bool = False,
    refresh: bool = False,
    timeout_s: float = 15.0,
    snapshot: dict | None = None,
) -> dict:
    """Screen a single associated VIRAC2 record. Online access always requires opt-in."""
    if type(online) is not bool or type(refresh) is not bool or not 0 < timeout_s <= 60:
        raise ValueError(
            "Expected boolean online and refresh, and timeout_s in (0, 60]"
        )
    now = datetime.now(timezone.utc)
    flags = []
    result = dict(
        status="no_counterpart",
        association="none",
        source_id=None,
        separation_arcsec=None,
        samples=0,
        groups=0,
        span_days=None,
        period_days=None,
        period_hours=None,
        grouped_fap=None,
        peaks=[],
        aliases=[],
        known_period_matches=[],
        checks=[],
        snapshot=None,
        flags=flags,
        checked_at=now.isoformat(),
        band="Ks",
        time_system="MJD as published",
        references=[
            _REFERENCE,
            "https://doi.org/10.18727/archive/68",
            "https://doi.org/10.1093/mnras/stae2797",
            "https://doi.org/10.1111/j.1365-2966.2008.12689.x",
        ],
        method=dict(
            name="Weighted floating-mean Lomb-Scargle",
            time_groups="MJD noon to noon",
            frequency_per_day=[_MIN_FREQ, _MAX_FREQ],
            minimum_groups=_MIN_NIGHTS,
            minimum_span_days=_MIN_SPAN,
            fap_method="Baluev",
            lead_limit=_FAP_LIMIT,
            version=1,
        ),
    )
    if not catalogs or not catalogs.get("target"):
        flags.append("Check the sky catalogs first. A VIRAC2 counterpart is required.")
        return result
    try:
        matches, blends = _counterparts(source, catalogs)
    except (ValueError, TypeError, KeyError):
        flags.append(
            "The catalog position or VIRAC2 association cannot be verified. Repeat the position check."
        )
        return dict(result, status="invalid_catalog", association="mismatch")
    in_radius = [m for m in matches if m["separation_arcsec"] <= _HOST_RADIUS]
    if not in_radius:
        flags.append(
            "No VIRAC2 counterpart within 0.3 arcseconds. Do not attribute a neighbor's variability to this source."
        )
        return result
    if len(in_radius) > 1:
        flags.append(
            "Several VIRAC2 objects could be the target. Resolve the association before checking a time series."
        )
        return dict(result, status="ambiguous", association="ambiguous")
    host = in_radius[0]
    identifier = host["source_id"]
    try:
        query = _epoch_query(identifier)
    except ValueError:
        flags.append("The VIRAC2 identifier is invalid.")
        return dict(result, status="invalid_catalog", association="mismatch")
    ambiguous = (
        (catalogs.get("host") or {}).get("status") != "candidate"
        or host.get("check_status") != "ok"
        or host.get("position_method") == "motion_unknown"
        or 3 * host.get("astrometric_error_bound_arcsec", 0) >= _HOST_RADIUS
    )
    result.update(
        source_id=identifier,
        separation_arcsec=host["separation_arcsec"],
        association="ambiguous" if ambiguous else "candidate",
        nearby_records=blends,
        catalog_checked_at=catalogs.get("checked_at"),
    )
    if ambiguous:
        flags.append(
            "There is one nearby VIRAC2 record, but its association with the Roman source is uncertain."
        )
    if len(blends) > 1:
        flags.append(
            "Nearby catalog records may be duplicates or blended sources. Examine the Roman pixels."
        )
    flags.append(
        "Historical Ks variability can mimic a transient. Its absence cannot exclude variability in Roman data."
    )
    data, check = resolve(
        query,
        cache_dir=cache_dir,
        online=online,
        replay=snapshot,
        now=now,
        timeout_s=timeout_s,
        refresh=refresh,
    )
    check["url"] = query.endpoint + "?" + urlencode(query.params)
    result["checks"].append(check)
    result["snapshot"] = data
    if data is None:
        flags.append("No verified historical epochs are available.")
        return json_safe(
            dict(
                result,
                status="offline" if check["status"] == "not_checked" else "unavailable",
            )
        )
    if data["truncated"]:
        flags.append(
            "The historical query was truncated. No period scan was attempted."
        )
        return json_safe(dict(result, status="unavailable"))
    if check["status"] != "ok":
        flags.append(
            "This check used an older snapshot. Refresh the archived measurements."
        )
    try:
        nightly, stats = _nightly(data["rows"], identifier)
    except (ValueError, TypeError, KeyError):
        flags.append(
            "Conflicting or invalid VIRAC2 records. No period scan was attempted."
        )
        return json_safe(dict(result, status="unavailable"))
    result.update(stats)
    if (
        len(nightly) < _MIN_NIGHTS
        or np.ptp(nightly[:, 0]) < _MIN_SPAN
        or np.ptp(nightly[:, 1]) < 1e-10
    ):
        flags.append(
            "A period scan needs variable Ks measurements on at least 20 nights spanning at least 10 days."
        )
        return json_safe(dict(result, status="insufficient_data"))
    flags.append(
        "The grouped false-alarm estimate assumes independent Gaussian noise. Crowding and the observing window can violate that assumption."
    )
    flags.append(
        "Review daily and yearly aliases, the half and double periods, and the spectral window. No phase transfer to Roman is assumed."
    )
    result["status"] = "inconclusive"
    result.update(_periods(nightly))
    if result["peaks"]:
        result["known_period_matches"] = _known_periods(result, catalogs)
        for report in result["known_period_matches"]:
            relation = {
                "same_period": "the period",
                "half_period": "half the period",
                "double_period": "twice the period",
            }[report["relation"]]
            flags.append(
                f"The strongest historical peak agrees with {relation} of {report['name']}. Check contamination and source identity."
            )
        gain = result["loo_prediction_gain"]
        if result["peaks"][0]["window_power"] >= 0.5:
            flags.append(
                "The strongest peak coincides with strong sampling-window power."
            )
        elif gain is None or gain <= 0:
            flags.append(
                "The peak does not improve leave-one-night-out prediction at the fitted frequency."
            )
        elif (
            result["grouped_fap"] is not None
            and result["grouped_fap"] <= _FAP_LIMIT
            and check["status"] == "ok"
        ):
            result["status"] = "periodic_lead"
            flags.append(
                "The historical record shows a possible repeating signal. Confirm its period and source independently."
            )
    return json_safe(result)
