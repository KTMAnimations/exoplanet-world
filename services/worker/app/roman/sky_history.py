"""Find public Roman WFI detector exposures covering one fixed ICRS position."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import datetime as dt
import math

from . import archive, mast_http
from .mast_http import ArchiveError, Cancel, Progress

_MAX_RESULTS = 5000
_MAX_VISITS = 100
_MAX_EXPOSURES = 200
_LEVELS = ("1", "2", "4")


@dataclass(frozen=True)
class _Exposure:
    program: int
    detector: str
    band: str
    visit: str
    dataset: str
    start: dt.datetime
    stop: dt.datetime
    levels: frozenset[str]


def _levels(value: object) -> frozenset[str]:
    # A detector file set may carry multiple levels. L4 includes products
    # other than catalogs, so never use these flags to synthesize filenames.
    if type(value) not in (str, int):
        return frozenset()
    parts = frozenset(s.strip() for s in str(value).split(","))
    return parts if parts.issubset(_LEVELS) else frozenset()


def _chunk(entries: list[_Exposure]) -> dict:
    ordered = sorted(entries, key=lambda e: (e.start, e.dataset))
    first = ordered[0]
    visits = list(dict.fromkeys(e.visit for e in ordered))
    return {
        "program": first.program,
        "detector": first.detector,
        "band": first.band,
        "first_utc": archive._stamp(first.start),
        "last_utc": archive._stamp(max(e.stop for e in ordered)),
        "visits": visits,
        "datasets": [e.dataset for e in ordered],
        "visit_count": len(visits),
        "dataset_count": len(ordered),
        "level_counts": {key: sum(key in e.levels for e in ordered) for key in _LEVELS},
        "raw_only_count": sum(e.levels == {"1"} for e in ordered),
        "unknown_levels": sum(not e.levels for e in ordered),
    }


def _groups(entries: list[_Exposure]) -> list[dict]:
    # Input is newest first. Keep each visit together whenever possible so
    # a subsequent visit query can reproduce a chunk without overlap.
    fields = defaultdict(lambda: defaultdict(list))
    for e in entries:
        fields[e.program, e.detector, e.band][e.visit].append(e)
    groups = []
    for visits in fields.values():
        chunks = []
        current = []
        count = 0
        for rows in visits.values():
            if current and (
                count >= _MAX_VISITS or len(current) + len(rows) > _MAX_EXPOSURES
            ):
                chunks.append(_chunk(current))
                current = []
                count = 0
            # A long single visit may itself exceed the hosted image budget.
            if len(rows) > _MAX_EXPOSURES:
                for i in range(0, len(rows), _MAX_EXPOSURES):
                    chunks.append(_chunk(rows[i : i + _MAX_EXPOSURES]))
                continue
            current.extend(rows)
            count += 1
        if current:
            chunks.append(_chunk(current))
        for i, group in enumerate(chunks, start=1):
            group.update(
                chunk=i,
                chunks=len(chunks),
                split_visits=[
                    v for v in group["visits"] if len(visits[v]) > _MAX_EXPOSURES
                ],
            )
            groups.append(group)
    return sorted(groups, key=lambda group: group["last_utc"], reverse=True)


def _read_row(row, seen, previous, start, end, skipped):
    """Validate a response before using its identifiers in a follow-up search."""
    try:
        name = row["fileSetName"]
        when = archive._utc(row["exposure_start_time"])
        if not isinstance(name, str) or not name:
            raise ValueError("Invalid dataset name.")
        key = when, name
        if name in seen or (previous and key >= previous):
            raise ArchiveError(
                "MAST sky history repeated or reordered an exposure. Retry the search."
            )
        if row["dataset_category"] != "detector" or row["exposure_type"] != "WFI_IMAGE":
            raise ArchiveError(
                "MAST returned a record outside the WFI detector selection."
            )
        seen[name] = archive._row_digest(row)
        if not isinstance(row["access"], str):
            raise ValueError("Invalid access status.")
        if row["access"] != "PUBLIC":
            skipped["nonpublic"] += 1
            return key, None
        program, detector, band = (
            row["program"],
            row["detector"],
            row["optical_element"],
        )
        visit = row["visit_id"]
        archive._selection(program, detector, band, "image")
        archive._dataset(program, visit, detector, band, name)
        distance = row["ang_sep"]
        if not archive._number(distance) or distance < 0:
            raise ValueError("Invalid detector separation.")
        if distance > 0 or (start and when < start) or (end and when >= end):
            skipped["excluded"] += 1
            return key, None
        if not row.get("exposure_end_time"):
            skipped["missing_end"] += 1
            return key, None
        stop = archive._utc(row["exposure_end_time"])
        if stop <= when:
            raise ValueError("Invalid exposure interval.")
        return key, _Exposure(
            program,
            detector,
            band,
            visit,
            name,
            when,
            stop,
            _levels(row.get("productLevel")),
        )
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ArchiveError("Invalid MAST sky-history detector metadata.") from exc


def sky_history(
    ra_deg: float,
    dec_deg: float,
    *,
    limit: int = 500,
    start_utc: str | None = None,
    end_utc: str | None = None,
    cancel: Cancel = None,
    progress: Progress = None,
) -> dict:
    """Return newest public, position-matched file sets across programs.

    The UTC range applies to exposure starts and excludes its upper bound.
    A group contains chronological IDs for one program, detector and filter.
    Discovery stops at the requested match count or a bounded scan cap.
    No product files are resolved or downloaded.
    """
    archive._position(ra_deg, dec_deg)
    if type(limit) is not int or not 1 <= limit <= _MAX_RESULTS:
        raise ValueError(f"Choose a sky-history limit from 1 to {_MAX_RESULTS}.")
    start = archive._utc(start_utc) if start_utc is not None else None
    end = archive._utc(end_utc) if end_utc is not None else None
    if start and end and start >= end:
        raise ValueError("The UTC start must precede the exclusive UTC end.")
    payload = {
        "target": [f"{ra_deg:.12f} {dec_deg:.12f}"],
        "radius": 0.2,
        "radius_units": "arcseconds",
        "conditions": [
            {"dataset_category": "detector"},
            {"exposure_type": "WFI_IMAGE"},
        ],
        "sort_by": ["exposure_start_time", "fileSetName"],
        "sort_desc": [True, True],
        "select_cols": archive._COLUMNS,
        "skip_count": False,
    }
    scan_limit = max(archive._PAGE, 5 * limit)
    page_limit = 2 + 2 * math.ceil(scan_limit / archive._PAGE)
    seen = {}
    exposures = []
    skipped = Counter()
    total = initial = previous = cursor = None
    pages = changes = overlaps = 0
    if cancel:
        cancel()
    with mast_http.session() as client:
        while (
            len(exposures) < limit
            and len(seen) < scan_limit
            and (total is None or len(seen) < total)
        ):
            if pages >= page_limit:
                raise ArchiveError(
                    "MAST returned too many short pages. Narrow the UTC range."
                )
            if progress:
                progress(f"Checking Roman WFI sky history from record {len(seen) + 1}.")
            rows, count, overlap = archive._page(
                client,
                payload,
                start=start,
                end=end,
                newest=True,
                cursor=cursor,
                seen=seen,
                count=min(archive._PAGE, scan_limit - len(seen)),
                cancel=cancel,
                progress=progress,
            )
            pages += 1
            overlaps += overlap
            if total is None:
                initial = count
            elif count != total:
                changes += 1
            total = count
            for row in rows:
                if cancel:
                    cancel()
                previous, exposure = _read_row(row, seen, previous, start, end, skipped)
                if exposure is not None:
                    exposures.append(exposure)
                    if len(exposures) == limit:
                        break
            if rows:
                cursor = rows[-1]
            if progress:
                progress(
                    f"Checked {len(seen)} of {total} WFI records. Matched {len(exposures)} public exposures."
                )
    if cancel:
        cancel()
    groups = _groups(exposures)
    raw_only = sum(group["raw_only_count"] for group in groups)
    truncated = len(seen) < total
    warnings = [
        "Exposure counts come from MAST metadata. Check inventory for public calibrated images or detector catalogs."
    ]
    if truncated:
        warnings.append(
            "Only the newest portion was checked. Narrow the UTC range to search earlier exposures."
        )
    if changes:
        warnings.append(
            "The archive count changed during the search. Recheck overlapping dates for late releases."
        )
    for key, reason in (
        ("nonpublic", "with restricted or unknown access"),
        ("excluded", "outside the exact point or UTC interval"),
        ("missing_end", "without an exposure end time"),
    ):
        n = skipped[key]
        if n:
            warnings.append(f"Excluded {n} record{'s' if n != 1 else ''} {reason}.")
    if not exposures:
        warnings.append(
            "No matching public detector exposures were found in the scanned records."
        )
    if raw_only:
        warnings.append(
            f"MAST lists only raw Level 1 data for {raw_only} exposure{'s' if raw_only != 1 else ''}."
        )
    if any(group["unknown_levels"] for group in groups):
        warnings.append("Some records have incomplete data-level metadata.")
    if any(group["split_visits"] for group in groups):
        warnings.append(
            "A visit spans multiple groups. Check dataset IDs when resolving products."
        )
    return {
        "checked_utc": archive._stamp(dt.datetime.now(dt.UTC)),
        "ra_deg": float(ra_deg),
        "dec_deg": float(dec_deg),
        "start_utc": archive._stamp(start) if start else None,
        "end_utc": archive._stamp(end) if end else None,
        "limit": limit,
        "scan_limit": scan_limit,
        "total_datasets": total,
        "initial_total_datasets": initial,
        "scanned_datasets": len(seen),
        "matched_datasets": len(exposures),
        "raw_only_datasets": raw_only,
        "nonpublic_datasets": skipped["nonpublic"],
        "excluded_datasets": skipped["excluded"],
        "missing_end_datasets": skipped["missing_end"],
        "search_pages": pages,
        "page_count_changes": changes,
        "overlap_datasets": overlaps,
        "truncated": truncated,
        "groups": groups,
        "warnings": warnings,
    }
