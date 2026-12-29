"""Small, read-only WFI selection summary for planning an archive search."""

from __future__ import annotations

import math
from statistics import median
import time

from . import acquisition
from .config import parse, utc_string, utc_time
from .mast_http import ArchiveError


def _direction(item):
    longitude = math.radians(item.ra)
    latitude = math.radians(item.dec)
    return (
        math.cos(latitude) * math.cos(longitude),
        math.cos(latitude) * math.sin(longitude),
        math.sin(latitude),
    )


def pointing_groups(items):
    """Suggest real detector centers for narrower, single-field MAST queries.

    Do not use proposal boresights as detector centers. Bound both runtime and
    response size for wide-area programs, and preserve RA wrap at the poles.
    """
    radius = 2 * math.sin(math.radians(0.08) / 2)
    anchors, groups = [], []
    ungrouped = 0
    for item in sorted(items, key=lambda p: (p.start_utc, p.dataset)):
        position = _direction(item)
        distances = [math.dist(position, anchor) for anchor in anchors]
        if distances and min(distances) <= radius:
            groups[distances.index(min(distances))].append((item, position))
        elif len(groups) < 24:
            anchors.append(position)
            groups.append([(item, position)])
        else:
            ungrouped += 1

    suggestions = []
    for group in groups:
        # Select the sampled center nearest the spherical centroid. A mean
        # of RA and Dec directly would send a 359°/1° group to RA 180°.
        center = tuple(
            math.fsum(position[j] for _, position in group) / len(group)
            for j in range(3)
        )
        sample = min(group, key=lambda row: math.dist(center, row[1]))[0]
        starts = [utc_time(p.start_utc) for p, _ in group]
        suggestions.append(
            {
                "ra_deg": sample.ra,
                "dec_deg": sample.dec,
                "exposures": len(group),
                "visits": len({p.visit_id for p, _ in group}),
                "bytes": sum(p.size for p, _ in group),
                "median_spacing_s": median(
                    (b - a).total_seconds() for a, b in zip(starts, starts[1:])
                )
                if len(starts) > 1
                else None,
            }
        )
    return sorted(suggestions, key=lambda g: -g["exposures"]), ungrouped


def summarize_products(items, audit):
    """Selection-only diagnostics. A public exposure may still lack usable flux."""
    start = end = None
    span_hours = cadence_seconds = None
    offset = 0.0
    if items:
        times = sorted(utc_time(p.start_utc) for p in items)
        stop = max(utc_time(p.end_utc) for p in items)
        start, end = utc_string(times[0]), utc_string(stop)
        span_hours = (stop - times[0]).total_seconds() / 3600
        if len(times) > 1:
            cadence_seconds = median(
                (b - a).total_seconds() for a, b in zip(times, times[1:])
            )
        ra, dec = items[0].ra, math.radians(items[0].dec)
        for p in items[1:]:
            d = math.radians(p.dec)
            h = (
                math.sin((dec - d) / 2) ** 2
                + math.cos(dec)
                * math.cos(d)
                * math.sin(math.radians(ra - p.ra) / 2) ** 2
            )
            offset = max(offset, 2 * math.degrees(math.asin(math.sqrt(min(h, 1)))))
    notes = []
    sensitivity = audit.get("sensitivity")
    if (
        isinstance(sensitivity, dict)
        and sensitivity.get("method") == "explicit_dataset_exclusion"
    ):
        notes.append(
            "This sensitivity test omits selected exposures. Compare it with the original search. "
            "Both reductions share data and cannot independently confirm a signal."
        )
    if audit.get("truncated"):
        notes.append("The exposure or scan limit was reached. Coverage is incomplete.")
    missing = len(audit.get("missing_products") or [])
    if missing:
        notes.append(f"{missing:,} exposures lack a public product at this data level.")
    unavailable = len(audit.get("absent_datasets") or [])
    if unavailable:
        notes.append(
            f"{unavailable:,} selected detector records no longer appear in MAST."
        )
    absent = len(audit.get("absent_visits") or [])
    if absent:
        notes.append(f"{absent:,} requested visits were absent.")
    # Only a warning. Different pointings, dithers or telescope rolls can
    # shift a target off one detector even if the nominal centers are close.
    if offset > 0.08:
        notes.append(
            "Pointings differ by more than 0.08° from the first exposure. Filter by sky position or split the fields before measuring a fixed roster."
        )
    groups, ungrouped = pointing_groups(items) if not audit.get("target") else ([], 0)
    if ungrouped:
        notes.append(
            f"The 24 pointing suggestions omit {ungrouped:,} exposures in other fields."
        )
    return {
        "checked_utc": audit.get("checked_utc") or utc_string(),
        "exposures": len(items),
        "visits": len({p.visit_id for p in items}),
        "bytes": sum(p.size for p in items),
        "first_utc": start,
        "last_utc": end,
        "span_hours": span_hours,
        "median_spacing_s": cadence_seconds,
        "max_offset_deg": offset if items else None,
        "pointings": groups,
        "ungrouped": ungrouped,
        "missing": missing,
        "truncated": bool(audit.get("truncated")),
        "warnings": notes,
    }


def selection(payload: dict):
    if payload.get("mode") not in ("commissioning", "archive"):
        raise ValueError("Choose an archive or commissioning selection.")
    if "sources_csv" in payload or "light_curve_csv" in payload:
        raise ValueError(
            "Do not include source or photometry files in an inventory query."
        )
    cfg, _, _, _ = parse(payload, None, hosted=True)
    return cfg


def inspect(payload: dict):
    cfg = selection(payload)
    deadline = time.monotonic() + 65

    def check():
        if time.monotonic() > deadline:
            raise ArchiveError(
                "Archive inventory took too long. Try a smaller selection."
            )

    items, audit = acquisition.discover_products(cfg, cancel=check)
    return summarize_products(items, audit)
