"""Resolve exposure midpoints before passing FITS copies to EXOTIC 4.3.1.

DATE-OBS defaults to exposure start under the FITS convention. MicroObservatory
UT-OBS contains the corresponding UTC start with better precision than MJD-OBS.
Explicit midpoint/end comments and TIMEPIXR override that default. Original
headers are never edited; EXOTIC receives an unambiguous midpoint on its copies.
"""
from dataclasses import dataclass
import math
import re

from astropy.time import Time, TimeDelta
from dateutil.parser import parse

from .liverpool_metadata import is_rise


@dataclass(frozen=True)
class ExposureTiming:
    time: Time
    source_key: str
    offset_seconds: float

    def manifest(self):
        return {"source_key": self.source_key, "offset_seconds": self.offset_seconds,
                "midpoint_utc": self.time.utc.isot, "source_scale": self.time.scale}


def exposure_midpoint(header) -> ExposureTiming:
    keys = ("BJD_TDB", "BJD_TBD", "BJD", "DATE-AVG", "JD-AVG", "MJD-AVG",
            "UT-OBS", "DATE-BEG", "DATE-OBS", "JULIAN", "MJD-OBS")
    if is_rise(header):
        # Use a time at the telescope for AltAz. Time.scale conversion alone
        # cannot remove the geometric light-travel delay from a BJD.
        keys = ("DATE-AVG", "JD-AVG", "MJD-AVG", "DATE-OBS", "DATE-BEG")
    key = next((key for key in keys if header.get(key) not in (None, "")), None)
    if key is None:
        raise ValueError("A science frame is missing an observation timestamp.")
    barycentric = key in {"BJD_TDB", "BJD_TBD", "BJD"}
    scale = "tdb" if key in {"BJD_TDB", "BJD_TBD"} else str(header.get("TIMESYS", "UTC")).strip().lower()
    if scale not in {"utc", "tai", "tt", "tdb", "tcb", "tcg", "ut1"}:
        raise ValueError(f"Unsupported FITS time scale: {scale}")
    if key == "BJD" and scale != "tdb":
        raise ValueError("BJD needs an explicit TDB time scale; its time standard is ambiguous.")
    try:
        if key.startswith("DATE") or key == "UT-OBS":
            value = str(header[key])
            if key == "DATE-OBS" and "T" not in value:
                value = f"{value}T{header['TIME-OBS']}"
            if key == "UT-OBS" and "T" not in value:
                value = f"{str(header['DATE-OBS']).split('T')[0]}T{value}"
            # Parse ISO strings directly with Astropy to retain fractional
            # seconds beyond Python datetime's microsecond precision.
            iso = re.fullmatch(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?)(Z|[+-]\d{2}:?\d{2})?", value)
            if iso:
                stamp = Time(iso[1].replace(" ", "T"), format="isot", scale=scale)
                zone = iso[2]
                if zone and zone != "Z":
                    hours, minutes = int(zone[1:3]), int(zone[-2:])
                    if hours > 23 or minutes > 59 or scale != "utc":
                        raise ValueError("Invalid timezone offset for the FITS time scale.")
                    offset = (hours * 3600 + minutes * 60) * (1 if zone[0] == "+" else -1)
                    stamp -= TimeDelta(offset, format="sec")
            else:
                stamp = Time(parse(value), scale=scale)
        else:
            stamp = Time(float(header[key]), format="mjd" if key.startswith("MJD") else "jd", scale=scale)
        if not math.isfinite(float(stamp.jd)):
            raise ValueError()
        comment = str(header.comments[key]).casefold()
        # Average-date keywords already describe a midpoint, independently of
        # TIMEPIXR (which may describe other time columns in the same header).
        if key.endswith("AVG"):
            fraction = .5
        elif "TIMEPIXR" in header:
            fraction = float(header["TIMEPIXR"])
            if not math.isfinite(fraction) or not 0 <= fraction <= 1:
                raise ValueError()
        elif re.search(r"mid(?:point|[- ]exposure)?|middle|center|centre", comment):
            fraction = .5
        elif re.search(r"\bend\b", comment):
            fraction = 1.
        elif re.search(r"\bstart\b|\bbegin", comment):
            fraction = 0.
        elif barycentric:
            fraction = .5
        elif key in {"UT-OBS", "DATE-BEG", "DATE-OBS", "MJD-OBS"}:
            fraction = 0.
        else:
            raise ValueError("JULIAN needs an exposure start/midpoint/end convention.")
        offset = 0.
        if fraction != .5:
            exposure = next((float(header[k]) for k in ("EXPTIME", "EXPOSURE", "EXP") if header.get(k) not in (None, "")), None)
            if exposure is None or not math.isfinite(exposure) or exposure <= 0:
                raise ValueError("An exposure-start/end timestamp needs a valid exposure time.")
            offset = (.5 - fraction) * exposure
            stamp += TimeDelta(offset, format="sec")
    except (TypeError, KeyError, OverflowError) as exc:
        raise ValueError("A science frame has invalid exposure timing metadata.") from exc
    return ExposureTiming(stamp, key, offset)


def midpoint_header(header, timing: ExposureTiming):
    result = header.copy()
    if is_rise(header):
        # RISE multi-exposure runs can repeat the same telescope state through
        # a sequence, including when several runs with different values are
        # combined. Use EXOTIC's target/site/UTC calculation for every frame.
        for key in ("AIRMASS", "TELALT"):
            result.remove(key, ignore_missing=True, remove_all=True)
        result.add_history("RISE airmass from target coordinates, observatory and UTC exposure midpoint")
    barycentric = timing.source_key in {"BJD_TDB", "BJD_TBD", "BJD"}
    for key in ("BJD_TDB", "BJD_TBD", "BJD", "JULIAN", "MJD-OBS", "DATE-AVG", "JD-AVG", "MJD-AVG", "TIME-OBS"):
        result.remove(key, ignore_missing=True, remove_all=True)
    if barycentric:
        result["BJD_TDB"] = (float(timing.time.tdb.jd), "Barycentric exposure midpoint (TDB)")
    utc = timing.time.utc
    utc.precision = 9
    result["UT-OBS"] = (utc.isot, "UTC exposure midpoint")
    result["DATE-OBS"] = (utc.isot, "UTC exposure midpoint")
    result["TIMESYS"] = "UTC"
    result["TIMEPIXR"] = .5
    result.add_history(f"Exoplanet World midpoint from {timing.source_key}; offset {timing.offset_seconds:g} s")
    return result
