"""Public Roman WFI detector exposures from MAST's mission-specific API.

A MAST file set can include several data levels. A detector image and its
per-exposure catalog must both be identified by *product* records. A search
hit, catalog-looking filename, or L4 mosaic by itself does not qualify.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass

from . import mast_http
from .mast_cache import download, download_receipt
from .mast_http import API, ArchiveError, Cancel, Progress, RevisionChanged

__all__ = [
    "ArchiveError",
    "Product",
    "RevisionChanged",
    "discover",
    "download",
    "download_receipt",
]

_BANDS = {"F062", "F087", "F106", "F129", "F146", "F158", "F184", "F213"}
_PRODUCTS = {"image": ("2", "_cal", ".asdf"), "catalog": ("4", "_cat", ".parquet")}
_PAGE = 128
_OVERLAP = 8
_BATCH = 64
_MAX_DATASETS = 100_000
_VECTORS = (
    "spatial_x",
    "spatial_y",
    "spatial_z",
    "velocity_x",
    "velocity_y",
    "velocity_z",
)
_COLUMNS = [
    "program",
    "visit_id",
    "fileSetName",
    "dataset_category",
    "productLevel",
    "exposure_type",
    "detector",
    "optical_element",
    "access",
    "ra",
    "dec",
    "exposure_start_time",
    "exposure_end_time",
    "effective_exposure_time",
    "exposure_time",
    "engineering_quality",
    "exposure_data_problem",
    "exposure_truncated",
    "ephemeris_time",
    "ephemeris_type",
    "ephemeris_reference_frame",
    *_VECTORS,
    "ArchiveFileID",
    "filedate",
    "calibration_software_version",
    "crds_context",
]


def _utc(value: str) -> dt.datetime:
    """MAST WFI times are ISO-8601 UTC, often with seven fractional digits."""
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[ T][0-9]{2}:[0-9]{2}"
        r"(?::[0-9]{2}(?:\.[0-9]{1,7})?)?(?:Z|[+-][0-9]{2}:[0-9]{2})?)?",
        value,
    ):
        raise ValueError("Expected an ISO UTC date or timestamp.")
    parsed = dt.datetime.fromisoformat(value)
    return (
        parsed.replace(tzinfo=dt.UTC)
        if parsed.tzinfo is None
        else (parsed.astimezone(dt.UTC))
    )


def _stamp(value: dt.datetime) -> str:
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _number(value: object) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _position(ra: float, dec: float) -> None:
    if not (_number(ra) and _number(dec) and 0 <= ra < 360 and -90 <= dec <= 90):
        raise ValueError("Expected finite ICRS coordinates in degrees.")


def _selection(program: int, detector: str, band: str, kind: str) -> None:
    if type(program) is not int or not 1 <= program <= 99_999:
        raise ValueError("A Roman program number must be an integer from 1 to 99999.")
    if not isinstance(detector, str) or not re.fullmatch(
        r"WFI(?:0[1-9]|1[0-8])", detector
    ):
        raise ValueError("Select a Roman detector from WFI01 to WFI18.")
    if not isinstance(band, str) or band not in _BANDS:
        raise ValueError("Select a Roman WFI imaging filter.")
    if not isinstance(kind, str) or kind not in _PRODUCTS:
        raise ValueError("Roman product kind must be image or catalog.")


def _visit(program: int, value: str) -> None:
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[0-9]{19}", value)
        or not value.startswith(f"{program:05d}")
    ):
        raise ValueError(
            "Visit IDs must be 19-digit strings starting with the program ID."
        )


def _dataset(program: int, visit: str, detector: str, band: str, value: str) -> None:
    _visit(program, visit)
    pattern = rf"r{visit}_[0-9]{{4}}_{detector.lower()}_{band.lower()}"
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError("Inconsistent Roman detector exposure ID.")


def dataset_visits(program, detector, band, datasets, visits=()):
    """Validate a bounded list of exact file sets and derive their visits."""
    if (
        not isinstance(datasets, Sequence)
        or isinstance(datasets, str)
        or not 1 <= len(datasets) <= 200
        or not all(isinstance(d, str) for d in datasets)
        or len(set(datasets)) != len(datasets)
    ):
        raise ValueError("Select 1 to 200 distinct WFI detector exposure IDs.")
    inferred = []
    for value in datasets:
        visit = value[1:20]
        _dataset(program, visit, detector, band, value)
        inferred.append(visit)
    if visits and set(visits) != set(inferred):
        raise ValueError("The requested visits and detector exposure IDs disagree.")
    return list(dict.fromkeys(inferred))


@dataclass(frozen=True)
class Product:
    """One public MAST product. The revision is metadata-based, not a byte digest."""

    program: int
    visit_id: str
    dataset: str
    detector: str
    band: str
    filename: str
    uri: str
    size: int
    start_utc: str
    end_utc: str
    exposure_s: float
    ra: float
    dec: float
    calibration: str
    crds_context: str
    filedate: str
    archive_id: str
    kind: str = "image"
    engineering_quality: str = ""
    exposure_data_problem: str = ""
    exposure_truncated: bool | None = None
    ephemeris: dict | None = None

    def __post_init__(self) -> None:
        _selection(self.program, self.detector, self.band, self.kind)
        _dataset(self.program, self.visit_id, self.detector, self.band, self.dataset)
        _, suffix, extension = _PRODUCTS[self.kind]
        if (
            self.filename != f"{self.dataset}{suffix}{extension}"
            or self.uri != f"mast:ROMAN/product/{self.filename}"
        ):
            raise ValueError("Inconsistent Roman product filename or MAST URI.")
        if type(self.size) is not int or self.size <= 0:
            raise ValueError("Expected a positive product size in bytes.")
        if not _number(self.exposure_s) or self.exposure_s <= 0:
            raise ValueError("Expected a positive exposure duration in seconds.")
        if _utc(self.start_utc) >= _utc(self.end_utc):
            raise ValueError("Invalid exposure time interval.")
        _utc(self.filedate)
        if not isinstance(self.archive_id, str) or not re.fullmatch(
            r"[0-9]+", self.archive_id
        ):
            raise ValueError("Expected an exact MAST archive file ID.")
        _position(self.ra, self.dec)
        for value in (
            self.calibration,
            self.crds_context,
            self.engineering_quality,
            self.exposure_data_problem,
        ):
            if (
                not isinstance(value, str)
                or len(value) > 256
                or (value and not value.isprintable())
            ):
                raise ValueError("Invalid Roman product metadata.")
        if (
            self.exposure_truncated is not None
            and type(self.exposure_truncated) is not bool
        ):
            raise ValueError("Invalid exposure truncation flag.")
        if self.ephemeris is not None:
            eph = self.ephemeris
            if (
                not isinstance(eph, dict)
                or set(eph) != {"time", "type", "ephemeris_reference_frame", *_VECTORS}
                or not all(_number(eph[k]) for k in ("time", *_VECTORS))
                or not all(
                    isinstance(eph[k], str)
                    for k in ("type", "ephemeris_reference_frame")
                )
            ):
                raise ValueError("Invalid MAST ephemeris.")

    @property
    def revision(self) -> str:
        canonical = json.dumps(
            asdict(self), sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        return hashlib.sha256(canonical.encode()).hexdigest()

    @property
    def url(self) -> str:
        return f"{API}/retrieve_product?product_name={self.filename}"

    @property
    def timing_meta(self) -> dict:
        meta = {
            "exposure": {
                "start_time": self.start_utc,
                "end_time": self.end_utc,
                "effective_exposure_time": self.exposure_s,
                "engineering_quality": self.engineering_quality,
            }
        }
        if self.ephemeris:
            meta["ephemeris"] = self.ephemeris.copy()
        return meta

    def to_dict(self) -> dict:
        return {**asdict(self), "revision": self.revision, "url": self.url}

    @classmethod
    def from_dict(cls, data: Mapping) -> Product:
        if not isinstance(data, Mapping):
            raise ValueError("Expected a Roman product record.")
        values = dict(data)
        revision = values.pop("revision", None)
        url = values.pop("url", None)
        try:
            product = cls(**values)
        except (TypeError, OverflowError) as exc:
            raise ValueError("Invalid Roman product record.") from exc
        if revision is not None and product.revision != revision:
            raise ValueError("Roman product revision mismatch.")
        if url is not None and product.url != url:
            raise ValueError("Invalid Roman product URL.")
        return product


def _ephemeris(row: dict) -> dict | None:
    if any(
        row.get(k) is None
        for k in (
            "ephemeris_type",
            "ephemeris_reference_frame",
            "ephemeris_time",
            *_VECTORS,
        )
    ):
        return None
    return {
        "time": row["ephemeris_time"],
        "type": row["ephemeris_type"],
        "ephemeris_reference_frame": row["ephemeris_reference_frame"],
        **{k: row[k] for k in _VECTORS},
    }


def _truncated(value: object) -> bool | None:
    if value in (None, "", "?"):
        return None
    if value in (True, "T", "TRUE"):
        return True
    if value in (False, "F", "FALSE"):
        return False
    raise ValueError("Invalid MAST truncation flag.")


def _associate(row: dict, item: dict, kind: str) -> Product:
    """Check the exact product link. For L4, filter and context may be file-set only."""
    level, suffix, extension = _PRODUCTS[kind]
    name = f"{row['fileSetName']}{suffix}{extension}"
    if (
        item["dataset"] != row["fileSetName"]
        or item["filename"] != name
        or item["uri"] != f"{row['fileSetName']}/{name}"
        or item["instrument_name"] != "WFI"
        or item["file_suffix"] != suffix
        or str(item["category"]) != level
        or item.get("filters") not in (None, "", row["optical_element"])
    ):
        raise ArchiveError("MAST product and exposure disagree. Repeat discovery.")
    if level not in str(row["productLevel"]).replace(" ", "").split(","):
        raise RevisionChanged("MAST product levels changed. Repeat discovery.")
    for key, col in (
        ("calibration_software_version", "calibration_software_version"),
        ("crds_context_used", "crds_context"),
    ):
        if item.get(key) and row.get(col) and item[key] != row[col]:
            raise RevisionChanged("MAST calibration changed. Repeat discovery.")
    exposure_s = row.get("effective_exposure_time")
    return Product(
        kind=kind,
        program=row["program"],
        dataset=row["fileSetName"],
        detector=row["detector"],
        band=row["optical_element"],
        visit_id=row["visit_id"],
        filename=name,
        uri=item["jdaviz_uri"],
        size=item["size"],
        start_utc=_stamp(_utc(row["exposure_start_time"])),
        end_utc=_stamp(_utc(row["exposure_end_time"])),
        exposure_s=row["exposure_time"] if exposure_s is None else exposure_s,
        ra=row["ra"],
        dec=row["dec"],
        calibration=item.get("calibration_software_version")
        or row.get("calibration_software_version")
        or "",
        crds_context=item.get("crds_context_used") or row.get("crds_context") or "",
        archive_id=str(row["ArchiveFileID"]),
        filedate=_stamp(_utc(row["filedate"])),
        engineering_quality=row.get("engineering_quality") or "",
        exposure_data_problem=row.get("exposure_data_problem") or "",
        exposure_truncated=_truncated(row.get("exposure_truncated")),
        ephemeris=_ephemeris(row),
    )


def _products(
    client, batch: list[dict], kind: str, cancel: Cancel, progress: Progress
) -> dict:
    indexed = {row["fileSetName"]: row for row in batch if row["access"] == "PUBLIC"}
    if not indexed:
        return {}
    response = mast_http.query(
        client,
        "post_list_products",
        {"dataset_ids": list(indexed)},
        cancel=cancel,
        progress=progress,
    )
    items = response.get("products")
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ArchiveError("Invalid MAST product list.")
    found = {}
    _, suffix, extension = _PRODUCTS[kind]
    for item in items:
        name = item.get("filename")
        if not isinstance(name, str):
            raise ArchiveError("Invalid MAST product filename.")
        if not name.endswith(suffix + extension):
            continue
        row = indexed.get(item.get("dataset"))
        if not row or item["access"] != "PUBLIC":
            continue
        product = _associate(row, item, kind)
        if product.dataset in found and found[product.dataset] != product:
            raise RevisionChanged(
                "Conflicting product revisions in a single MAST response."
            )
        found[product.dataset] = product
    return found


def _interval(start: dt.datetime | None, end: dt.datetime | None) -> str:
    # Query a whole-second superset. Open-ended "date.." currently matches no
    # rows at MAST. Apply microsecond and exclusive upper bounds again locally.
    lo = start.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S") if start else ""
    hi = ""
    if end:
        high = end + dt.timedelta(seconds=1) if end.microsecond else end
        hi = high.strftime("%Y-%m-%dT%H:%M:%S")
    if lo and hi:
        return f"{lo}..{hi}"
    return f">={lo}" if lo else f"<={hi}"


def _row_digest(row: dict) -> bytes:
    # Keep only a compact check of each file set across pages. Query-specific
    # fields added by MAST (such as search position) are excluded.
    metadata = [row.get(col) for col in _COLUMNS]
    return hashlib.sha256(json.dumps(metadata, separators=(",", ":")).encode()).digest()


def _page(
    client,
    payload: dict,
    *,
    start: dt.datetime | None,
    end: dt.datetime | None,
    newest: bool,
    cursor: dict | None,
    seen: dict[str, bytes],
    count: int,
    cancel: Cancel,
    progress: Progress,
) -> tuple[list[dict], int, int]:
    """Seek by exposure UTC, then check the exact file-set boundary.

    Inserting a new observation at the front of a descending search shifts
    *every* offset. Query only the unscanned time range, including the last
    row as a continuity check. MAST accepts whole-second search bounds, so
    rows in the same second are ordered by their lossless dataset names.
    """
    conditions = payload["conditions"]
    if cursor is not None:
        when = _utc(cursor["exposure_start_time"])
        # Round an exact whole-second boundary outwards as well. The original
        # temporal selection is still applied exactly during row validation.
        if newest:
            end = when + dt.timedelta(microseconds=1)
        else:
            start = when - dt.timedelta(microseconds=1)
    if start or end:
        conditions = [*conditions, {"exposure_start_time": _interval(start, end)}]
    requested = count + (_OVERLAP if cursor is not None else 0)
    page = mast_http.query(
        client,
        "search",
        {**payload, "conditions": conditions, "limit": requested, "offset": 0},
        cancel=cancel,
        progress=progress,
    )
    rows, total = page.get("results"), page.get("totalResults")
    if (
        type(total) is not int
        or total < 0
        or not isinstance(rows, list)
        or not all(isinstance(row, dict) for row in rows)
        or len(rows) > min(requested, total)
        or (not rows and total)
    ):
        raise ArchiveError("Invalid or incomplete MAST search page.")

    if cursor is None:
        return rows, total, 0
    overlap = set()
    for i, row in enumerate(rows):
        name = row.get("fileSetName")
        if not isinstance(name, str) or name not in seen or name in overlap:
            raise ArchiveError("MAST exposure boundary moved. Repeat discovery.")
        if seen[name] != _row_digest(row):
            raise RevisionChanged(
                "A MAST boundary exposure was revised. Repeat discovery."
            )
        overlap.add(name)
        if name == cursor["fileSetName"]:
            first = i + 1
            if first == len(rows) and first < total:
                raise ArchiveError("MAST returned a non-advancing exposure page.")
            return rows[first : first + count], len(seen) + total - first, first
    raise ArchiveError("Missing MAST exposure boundary. Repeat discovery.")


def discover(
    program: int,
    *,
    detector: str = "WFI06",
    band: str = "F146",
    visits: Sequence[str] = (),
    datasets: Sequence[str] | None = None,
    start_utc: str | None = None,
    end_utc: str | None = None,
    limit: int = 1000,
    newest: bool = False,
    target: tuple[float, float] | None = None,
    kind: str = "image",
    cancel: Cancel = None,
    progress: Progress = None,
    audit: dict | None = None,
) -> list[Product]:
    """Discover public detector products for exposure starts in [start, end).

    Use exact 19-digit visit strings (leading zero significant). Returned
    products are chronological, even when asking for the newest N. A query
    scans at most max(256, 5*N) file sets, capped at 100,000. Pass an audit
    dict to distinguish truncated scans, absent visits and unprocessed data.
    """
    _selection(program, detector, band, kind)
    if type(limit) is not int or not 1 <= limit <= _MAX_DATASETS:
        raise ValueError(f"Product limit must be from 1 to {_MAX_DATASETS}.")
    if type(newest) is not bool:
        raise ValueError("newest must be true or false.")
    if (
        not isinstance(visits, Sequence)
        or isinstance(visits, str)
        or len(visits) > 1000
    ):
        raise ValueError("Pass a sequence of at most 1000 exact visit IDs.")
    for visit in visits:
        _visit(program, visit)
    if datasets is not None:
        visits = dataset_visits(program, detector, band, datasets, visits)
    exact = set(datasets or ())
    visit_set = set(visits)
    start = _utc(start_utc) if start_utc is not None else None
    end = _utc(end_utc) if end_utc is not None else None
    if start and end and start >= end:
        raise ValueError("The UTC start must precede the exclusive UTC end.")
    conditions = [
        {"program": program},
        {"dataset_category": "detector"},
        {"exposure_type": "WFI_IMAGE"},
        {"detector": detector},
        {"optical_element": band},
    ]
    if exact:
        conditions.append({"fileSetName": ",".join(sorted(exact))})
    elif visit_set:
        conditions.append({"visit_id": ",".join(sorted(visit_set))})
    payload = {
        "conditions": conditions,
        "sort_by": ["exposure_start_time", "fileSetName"],
        "sort_desc": [newest, newest],
        "skip_count": False,
        "select_cols": _COLUMNS,
    }
    if target is not None:
        if not isinstance(target, tuple | list) or len(target) != 2:
            raise ValueError("Expected an (RA, Dec) pair in ICRS degrees.")
        _position(*target)
        # MAST reports ang_sep=0 for a point contained in the detector footprint.
        payload.update(
            target=[f"{target[0]:.12f} {target[1]:.12f}"],
            radius=0.2,
            radius_units="arcseconds",
        )

    scan_limit = min(_MAX_DATASETS, max(256, limit * 5))
    report = audit if audit is not None else {}
    report.clear()
    report.update(
        program=program,
        detector=detector,
        band=band,
        kind=kind,
        visits=sorted(visit_set),
        start_utc=_stamp(start) if start else None,
        end_utc=_stamp(end) if end else None,
        newest=newest,
        target=list(target) if target is not None else None,
        limit=limit,
        scan_limit=scan_limit,
        complete=False,
        scan_complete=False,
        initial_total_datasets=None,
        total_datasets=None,
        page_count_changes=0,
        overlap_datasets=0,
        scanned_datasets=0,
        excluded_datasets=0,
        missing_products=[],
        returned_products=0,
        bytes=0,
        search_pages=0,
    )
    results: list[Product] = []
    if exact:
        report["requested_datasets"] = sorted(exact)
    seen: dict[str, bytes] = {}
    observed_visits: set[str] = set()
    last = None
    cursor = None
    total = None
    scanned = 0
    # A growing release or a server returning very short pages cannot turn
    # a single poll into an indefinite search.
    page_limit = 2 + 2 * math.ceil(scan_limit / _PAGE)
    with mast_http.session() as client:
        while (
            scanned < scan_limit
            and len(results) < limit
            and (total is None or scanned < total)
        ):
            if report["search_pages"] >= page_limit:
                raise ArchiveError(
                    "MAST returned too many incomplete pages. Narrow the UTC range."
                )
            if progress:
                progress(
                    f"Checking Roman program {program}, {detector} {band} from record {scanned + 1}."
                )
            count = min(_PAGE, scan_limit - scanned)
            rows, current, overlap = _page(
                client,
                payload,
                start=start,
                end=end,
                newest=newest,
                cursor=cursor,
                seen=seen,
                count=count,
                cancel=cancel,
                progress=progress,
            )
            report["search_pages"] += 1
            report["overlap_datasets"] += overlap
            if total is None:
                report["initial_total_datasets"] = current
            elif total != current:
                report["page_count_changes"] += 1
            report["total_datasets"] = total = current
            if rows:
                cursor = rows[-1]
            # MAST can return dozens of ancillary files per exposure. Avoid
            # resolving a whole batch for the final few requested products.
            i = 0
            while i < len(rows):
                if cancel:
                    cancel()
                remaining = limit - len(results)
                batch_size = min(_BATCH, max(8, remaining)) if i == 0 else _BATCH
                batch = rows[i : i + batch_size]
                i += len(batch)
                eligible = {}
                for row in batch:
                    try:
                        name = row["fileSetName"]
                        visit = row["visit_id"]
                        _dataset(program, visit, detector, band, name)
                        if (
                            row["program"] != program
                            or row["detector"] != detector
                            or row["optical_element"] != band
                            or row["dataset_category"] != "detector"
                            or row["exposure_type"] != "WFI_IMAGE"
                            or (visit_set and visit not in visit_set)
                            or (exact and name not in exact)
                            or not isinstance(row["access"], str)
                        ):
                            raise ArchiveError(
                                "MAST returned records outside the requested selection."
                            )
                        when = _utc(row["exposure_start_time"])
                        key = (when, name)
                        if name in seen or (
                            last is not None and (key > last if newest else key < last)
                        ):
                            raise ArchiveError(
                                "MAST page order changed or repeated. Repeat discovery."
                            )
                        seen[name] = _row_digest(row)
                        last = key
                        if (start and when < start) or (end and when >= end):
                            continue
                        if target is not None:
                            if not _number(row["ang_sep"]) or row["ang_sep"] < 0:
                                raise ArchiveError(
                                    "Invalid angular separation returned by MAST."
                                )
                            if row["ang_sep"] > 0:
                                continue
                        eligible[name] = row
                    except (KeyError, TypeError, ValueError, OverflowError) as exc:
                        raise ArchiveError("Malformed MAST detector record.") from exc
                try:
                    found = _products(
                        client, list(eligible.values()), kind, cancel, progress
                    )
                except (KeyError, TypeError, ValueError, OverflowError) as exc:
                    raise ArchiveError("Malformed MAST product record.") from exc
                for row in batch:
                    scanned += 1
                    name = row["fileSetName"]
                    if name not in eligible:
                        report["excluded_datasets"] += 1
                        continue
                    observed_visits.add(row["visit_id"])
                    product = found.get(name)
                    if product is None:
                        report["missing_products"].append(name)
                        continue
                    results.append(product)
                    if len(results) == limit:
                        break
                report.update(scanned_datasets=scanned, returned_products=len(results))
                if progress:
                    progress(
                        f"Checked {scanned} of {total} detector exposures. Found {len(results)} public {kind} products."
                    )
                if len(results) == limit:
                    break

    if cancel:
        cancel()
    complete = scanned == total
    if exact and complete:
        report["absent_datasets"] = sorted(exact - seen.keys())
    no_products = sorted(visit_set - {p.visit_id for p in results})
    report.update(
        checked_utc=_stamp(dt.datetime.now(dt.UTC)),
        scan_complete=complete,
        truncated=not complete,
        bytes=sum(p.size for p in results),
        missing_visits=no_products if complete else [],
        unassessed_visits=[] if complete else no_products,
        absent_visits=sorted(visit_set - observed_visits) if complete else [],
        complete=bool(results)
        and complete
        and not report.get("absent_datasets")
        and not report["missing_products"]
        and not no_products,
    )
    return sorted(results, key=lambda p: (p.start_utc, p.dataset))
