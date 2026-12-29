"""Offline, site-specific transit windows from a single Roman evidence export."""

from __future__ import annotations

import hashlib
import json
import math
import re
import stat
import struct
import zipfile
import zlib
from datetime import datetime
from pathlib import Path

import erfa
import numpy as np
from astropy import units as u
from astropy.constants import c
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.time import Time
from astropy.utils import iers

from .transit_vetting import prediction

_SCHEMA = "roman-evidence-v1"
_DAY = 86400
_STEP_MINUTES = 5
_MAX_DAYS = 31
_MAX_SAMPLES = 50000


def _number(value, label):
    if type(value) not in (float, int) or not -1e100 < value < 1e100:
        raise ValueError(f"Expected a finite number for {label}.")
    return float(value)


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate evidence JSON key.")
    return obj


def _evidence(path):
    """Read only bounded JSON. Never extract, load arrays or execute a member."""
    path = Path(path)
    if not path.is_file() or not 22 < path.stat().st_size <= 256 * 1024**2:
        raise ValueError("Expected a per-result ZIP of at most 256 MiB.")
    try:
        with path.open("rb") as stream:
            # The exporter writes an ordinary single-disk archive without a
            # comment. Bound the directory before ZipFile constructs its entries.
            offset = stream.seek(-22, 2)
            tag, disk, first, count, total, size, pos, comment = struct.unpack(
                "<4s4H2IH", stream.read(22)
            )
            if (
                tag != b"PK\x05\x06"
                or disk
                or first
                or comment
                or count != total
                or total > 128
                or size > 65536
                or pos + size != offset
            ):
                raise ValueError("Unsupported or oversized evidence ZIP directory.")
            with zipfile.ZipFile(stream) as archive:
                names = archive.namelist()
                if (
                    len(set(names)) != total
                    or len(names) != total
                    or any(
                        "/" in name or "\\" in name or not name.isprintable()
                        for name in names
                    )
                ):
                    raise ValueError("Duplicate or inconsistent evidence ZIP entries.")
                content = {}
                for name, limit in (
                    ("manifest.json", 65536),
                    ("metadata.json", 4 * 1024**2),
                ):
                    entry = archive.getinfo(name)
                    if (
                        entry.orig_filename != name
                        or entry.flag_bits & 1
                        or stat.S_IFMT(entry.external_attr >> 16)
                        not in (0, stat.S_IFREG)
                        or entry.compress_type
                        not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        or not 0 < entry.file_size <= limit
                    ):
                        raise ValueError(f"Unsupported or oversized {name}.")
                    with archive.open(entry) as member:
                        content[name] = member.read(limit + 1)
                    if len(content[name]) != entry.file_size:
                        raise ValueError(f"Truncated {name}.")
        manifest = json.loads(
            content["manifest.json"].decode(), object_pairs_hook=_unique
        )
        payload = content["metadata.json"]
        digest = hashlib.sha256(payload).hexdigest()
        record = manifest["files"]["metadata.json"]
        if (
            manifest["schema"] != _SCHEMA
            or record["sha256"] != digest
            or record["bytes"] != len(payload)
        ):
            raise ValueError("Evidence metadata size, checksum or schema mismatch.")
        meta = json.loads(payload.decode(), object_pairs_hook=_unique)
        if meta["schema"] != _SCHEMA:
            raise ValueError("Unsupported result metadata schema.")
        return meta, digest
    except (
        KeyError,
        TypeError,
        zipfile.BadZipFile,
        NotImplementedError,
        EOFError,
        RecursionError,
        zlib.error,
        struct.error,
        UnicodeError,
        json.JSONDecodeError,
    ) as exc:
        raise ValueError("Invalid per-result Roman evidence ZIP.") from exc


def _select(meta, refined):
    source, signal = meta.get("source"), meta.get("signal")
    if not isinstance(source, dict) or not isinstance(source.get("source_id"), str):
        raise ValueError("Missing evidence source.")
    sid = source["source_id"]
    if not sid.strip() or not sid.isprintable() or len(sid) > 1024:
        raise ValueError("Invalid source identifier.")
    if meta.get("data_kind", "unknown") not in (
        "science",
        "synthetic",
        "imported",
        "commissioning",
        "unknown",
    ):
        raise ValueError("Unknown evidence origin.")
    if refined:
        if (
            not isinstance(signal, dict)
            or signal.get("kind") != "transit"
            or signal.get("source_id") != sid
            or signal.get("time_system") != "BJD_TDB"
        ):
            raise ValueError("A matching BJD_TDB discovery transit is required.")
        context = meta.get("context")
        fit = context.get("refinement") if isinstance(context, dict) else None
        if not isinstance(fit, dict) or fit.get("status") != "fitted":
            raise ValueError("No saved refined transit fit.")
        if any(
            fit[k] != signal.get(field)
            for k, field in (
                ("original_period_days", "period_days"),
                ("original_epoch", "epoch"),
            )
            if k in fit
        ):
            raise ValueError("The refinement belongs to a different ephemeris.")
        signal = fit.get("signal")
    if not isinstance(signal, dict) or signal.get("kind") != "transit":
        raise ValueError("A periodic transit signal is required.")
    if signal.get("source_id") != source["source_id"]:
        raise ValueError("Transit signal and source identifiers differ.")
    if meta.get("time_system") != "BJD_TDB" or signal.get("time_system") != "BJD_TDB":
        raise ValueError("Both the curve and the selected ephemeris must use BJD_TDB.")
    ra, dec = (_number(source.get(key), key) for key in ("ra_deg", "dec_deg"))
    if not (0 <= ra < 360 and -90 <= dec <= 90):
        raise ValueError("Invalid ICRS coordinates.")
    epoch, period, duration = (
        _number(signal.get(key), key)
        for key in ("epoch", "period_days", "duration_hours")
    )
    if not (2400000 < epoch < 2600000 and 0 < duration < 24 * period):
        raise ValueError(
            "Expected a full BJD epoch, positive period and shorter duration."
        )
    # Validate exactly the timing matrix used by the shared prediction code.
    fits = signal.get("fits", {})
    for name, key in (
        ("trapezoid", "timing_cov_days2"),
        ("timing_grid", "timing_second_moment_days2"),
    ):
        if not isinstance(fits, dict) or not isinstance(fits.get(name, {}), dict):
            raise ValueError("Invalid saved transit fit.")
        cov = fits.get(name, {}).get(key)
        if cov is not None:
            if (
                not isinstance(cov, list)
                or len(cov) != 2
                or any(not isinstance(row, list) or len(row) != 2 for row in cov)
            ):
                raise ValueError("Expected a two-parameter timing covariance.")
            a, b, d, e = (_number(v, "timing covariance") for row in cov for v in row)
            if a < 0 or e < 0 or not math.isclose(b, d) or b * b > a * e * (1 + 1e-10):
                raise ValueError("Invalid timing covariance.")
            break
    return sid, SkyCoord(ra, dec, unit="deg", frame="icrs"), signal


class _Observer:
    """Local ERFA state. No reliance on Astropy's auto-updating IERS singleton."""

    def __init__(self, site, target):
        self.site, self.target = site, target
        self.table = iers.IERS_A.read(iers.IERS_A_FILE)
        self.status = "measured"

    def _state(self, utc):
        t = Time(utc, format="jd", scale="utc")
        jd = (t.jd1, t.jd2)
        ut, a = self.table.ut1_utc(*jd, return_status=True)
        x, y, b = self.table.pm_xy(*jd, return_status=True)
        if np.any((a < 0) | (b < 0)):
            self.status = "nearest_available"
        elif self.status == "measured" and np.any(
            (a == iers.FROM_IERS_A_PREDICTION) | (b == iers.FROM_IERS_A_PREDICTION)
        ):
            self.status = "predicted"
        # ERFA apco13 uses the built-in epv00 Earth ephemeris. Zero
        # pressure disables refraction. Longitude is positive east.
        site = self.site
        dut = ut.to_value(u.s)
        state, _ = erfa.apco13(
            *jd,
            dut,
            site.lon.rad,
            site.lat.rad,
            site.height.to_value(u.m),
            x.to_value(u.rad),
            y.to_value(u.rad),
            0,
            10,
            0,
            0.55,
        )
        return state, jd, dut

    def bjd(self, utc):
        state, jd, dut = self._state(utc)
        tt = erfa.taitt(*erfa.utctai(*jd))
        a, b = erfa.utcut1(*jd, dut)
        # Site-dependent TT to TDB, followed by the projected observer
        # displacement in light days. Keep split JDs until the last addition.
        dt = erfa.dtdb(
            *tt,
            (a % 1 + b + 0.5) % 1,
            self.site.lon.rad,
            np.hypot(self.site.x, self.site.y).to_value(u.km),
            self.site.z.to_value(u.km),
        )
        tdb1, tdb2 = erfa.tttdb(*tt, dt)
        delay = state["eb"] @ self.target.cartesian.xyz.value / c.to_value(u.au / u.day)
        return tdb1 + (tdb2 + delay)

    def utc(self, bjd):
        # Invert each boundary separately. Light time changes during a transit.
        utc = np.array(bjd, dtype=float)
        for _ in range(6):
            delta = bjd - self.bjd(utc)
            if np.max(np.abs(delta)) * _DAY <= 0.0001:
                return utc
            utc += delta
        raise ValueError("Observer light-time inversion did not converge.")

    def altitudes(self, utc):
        state, _, _ = self._state(utc)

        def altitude(angles):
            return 90 - np.rad2deg(erfa.atioq(*angles, state)[1])

        star = erfa.atciqz(self.target.ra.rad, self.target.dec.rad, state)
        # Sun-to-observer direction reversed, aberrated and rotated into CIRS.
        sun = erfa.ab(-state["eh"], state["v"], state["em"], state["bm1"])
        return altitude(star), altitude(erfa.c2s(erfa.rxp(state["bpn"], sun)))


def _date(text):
    if not isinstance(text, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", text
    ):
        raise ValueError("Use absolute UTC timestamps such as 2026-07-01T00:00:00Z.")
    date = datetime.fromisoformat(text)
    if not 1973 <= date.year < 2100:
        raise ValueError("Use UTC dates from 1973 through 2099.")
    return float(Time(text, format="isot", scale="utc").jd)


def observing_windows(
    evidence: str | Path,
    *,
    latitude_deg: float,
    longitude_east_deg: float,
    height_m: float,
    start_utc: str,
    end_utc: str,
    refined: bool = False,
) -> dict:
    """Full contact-plus-timing windows with nominal centers in [start, end)."""
    lat, lon, height = (
        _number(v, key)
        for v, key in (
            (latitude_deg, "latitude"),
            (longitude_east_deg, "east longitude"),
            (height_m, "height"),
        )
    )
    if not (-90 <= lat <= 90 and -180 <= lon <= 180 and -500 <= height <= 9000):
        raise ValueError(
            "Invalid terrestrial latitude, east longitude or height in metres."
        )
    start, stop = _date(start_utc), _date(end_utc)
    if not 0 < stop - start <= _MAX_DAYS:
        raise ValueError("Use an increasing UTC interval of at most 31 days.")
    if type(refined) is not bool:
        raise ValueError("Refined fit selection must be explicit and Boolean.")
    meta, digest = _evidence(evidence)
    source_id, target, signal = _select(meta, refined)
    site = EarthLocation.from_geodetic(lon * u.deg, lat * u.deg, height * u.m)
    observer = _Observer(site, target)
    epoch, period = signal["epoch"], signal["period_days"]
    lower, upper = observer.bjd([start, stop])
    if period < (upper - lower) / 513:
        raise ValueError("Too many predicted events. Shorten the UTC interval.")
    first, last = (
        math.floor((lower - epoch) / period),
        math.ceil((upper - epoch) / period),
    )
    events = [
        prediction(signal, k)
        for k in range(first, last + 1)
        if lower <= epoch + k * period < upper
    ]
    if len(events) > 512:
        raise ValueError("Too many predicted events. Shorten the UTC interval.")
    baseline = signal.get("baseline_end")
    if baseline is not None:
        baseline = _number(baseline, "fit baseline")
        if not 2400000 < baseline < 2600000:
            raise ValueError("Expected a full BJD_TDB baseline endpoint.")
    windows = []
    if events:
        bjd = np.array(
            [[p["start"], p["epoch"], p["end"]] for p in events], dtype=float
        )
        if (
            not np.isfinite(bjd).all()
            or np.any(np.diff(bjd) <= 0)
            or np.max(bjd[:, 2] - bjd[:, 0]) > _MAX_DAYS
        ):
            raise ValueError(
                "Invalid or excessively broad windows. Choose dates closer to the fit."
            )
        utc = observer.utc(bjd)
        if np.any(np.diff(utc) <= 0):
            raise ValueError("Predicted brackets are too narrow to resolve in UTC.")
        # Include both boundaries and the actual midpoint, even for short dips.
        halves = np.ceil(np.max(np.diff(utc), axis=1) * 1440 / _STEP_MINUTES).astype(
            int
        )
        if np.sum(2 * halves + 1) > _MAX_SAMPLES:
            raise ValueError(
                "Overlapping uncertainty windows require a shorter UTC interval."
            )
        grids = [
            np.r_[np.linspace(a, m, n + 1), np.linspace(m, b, n + 1)[1:]]
            for (a, m, b), n in zip(utc, halves)
        ]
        alt, sun = observer.altitudes(np.concatenate(grids))
        if not np.all(np.isfinite(alt) & np.isfinite(sun)):
            raise ValueError("Observer altitudes could not be evaluated.")
        iso = Time(utc, format="jd", scale="utc", precision=3).isot
        offset = 0
        for p, times, labels, grid in zip(events, utc, iso, grids):
            sl = slice(offset, offset + len(grid))
            offset += len(grid)
            err = p["epoch_err_days"]
            windows.append(
                {
                    "cycle": p["cycle"],
                    "start_utc": labels[0] + "Z",
                    "mid_utc": labels[1] + "Z",
                    "end_utc": labels[2] + "Z",
                    "start_bjd_tdb": p["start"],
                    "mid_bjd_tdb": p["epoch"],
                    "end_bjd_tdb": p["end"],
                    "timing_sigma_minutes": err * 1440 if err is not None else None,
                    "timing_resolved": p["timing_resolved"],
                    "timing_status": "resolved"
                    if p["timing_resolved"]
                    else ("duration_only" if err is None else "overlapping_cycles"),
                    "fully_in_interval": bool(start <= times[0] and times[2] <= stop),
                    "after_fit_baseline": p["start"] > baseline
                    if baseline is not None
                    else None,
                    "min_target_alt_deg": float(np.min(alt[sl])),
                    "max_sun_alt_deg": float(np.max(sun[sl])),
                    "samples": len(grid),
                }
            )
    return {
        "source_id": source_id,
        "data_kind": meta.get("data_kind", "unknown"),
        "metadata_sha256": digest,
        "fit": "refined" if refined else "discovery",
        "ra_deg": float(target.ra.deg),
        "dec_deg": float(target.dec.deg),
        "epoch_bjd_tdb": epoch,
        "period_days": period,
        "duration_hours": signal["duration_hours"],
        "fit_baseline_end_bjd_tdb": baseline,
        "latitude_deg": lat,
        "longitude_east_deg": lon,
        "height_m": height,
        "interval_start_utc": start_utc,
        "interval_end_utc": end_utc,
        "earth_orientation": observer.status,
        "max_step_minutes": _STEP_MINUTES,
        "iers_end_mjd": float(observer.table["MJD"][-1].value),
        "notes": [
            "Nominal centers in [start, end). Full duration plus three timing sigmas on each side where available.",
            "Unresolved timing means nominal contacts only or overlapping cycles. Confirm the ephemeris before observing.",
            "Fixed ICRS direction and built-in ERFA ephemeris. Recheck future leap seconds and updated timing fits.",
            "Dates outside the bundled Earth orientation table use the nearest tabulated values.",
            "Sampled airless altitudes omit weather, terrain and instrument limits. No observations are scheduled.",
        ],
        "windows": windows,
    }
