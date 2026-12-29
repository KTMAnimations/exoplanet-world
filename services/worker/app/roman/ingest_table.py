"""Strict, local long-format observation and target tables.

A temporary index allows unsorted observations of many stars without materializing
every light curve at once. Nothing in input rows is interpreted as a path, code,
serialization directive, or a data-quality override.
"""

from __future__ import annotations

import csv
import hashlib
import math
import re
import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from .models import TIME_SYSTEMS, LightCurve, Source


class IngestError(ValueError):
    """Malformed, ambiguous or mutually inconsistent measurements."""


Cancel = Callable[[], None] | None
Progress = Callable[[str], None] | None

# Only these fields can enter the source model from an input table.
_COORDS = {"ra_deg", "dec_deg"}
_STELLAR = {"f146_mag", "radius_solar", "mass_solar"}
_MOTION = {"ref_epoch", "pmra_masyr", "pmdec_masyr"}
_SOURCE = {"source_id"} | _COORDS | _STELLAR | _MOTION
_REQUIRED = {
    "source_id",
    "time",
    "time_system",
    "flux",
    "error",
    "band",
    "quality",
    "exposure_s",
}
_EXTRA = {
    "x_px",
    "y_px",
    "centroid_dx",
    "centroid_dy",
    "aperture_flux",
    "aperture_error",
    "background",
    "detector",
    "nn_arcsec",
}
_ALLOWED = (
    _REQUIRED
    | _SOURCE
    | _EXTRA
    | {"flux_kind", "flux_unit", "reference_flux", "exposure_id"}
)
_CONSTANTS = _SOURCE | {
    "time_system",
    "band",
    "quality",
    "exposure_s",
    "flux_kind",
    "flux_unit",
    "reference_flux",
}
_REHEARSAL = {
    "source_id": "F146_zero_based_file_index",
    "ra_deg": "ra_icrs_deg",
    "dec_deg": "dec_icrs_deg",
    "f146_mag": "F146_AB",
}
_REHEARSAL_INFO = {"field", "detector", "x_px", "y_px", "q"}
_UNITS = frozenset(
    {
        "nJy",
        "uJy",
        "µJy",
        "μJy",
        "mJy",
        "Jy",
        "MJy",
        "MJy/sr",
        "electron",
        "electrons",
        "e-",
        "electron/s",
        "electrons/s",
        "e-/s",
        "DN",
        "DN/s",
        "ADU",
        "ADU/s",
        "count",
        "counts",
        "count/s",
        "counts/s",
        "relative",
        "normalized",
        "dimensionless",
        "arbitrary",
        "1",
    }
)
_MAX_LINE = 65536
_MAX_COLUMNS = 512
_MAX_FIELD = 256
_MAX_ROWS = 10_000_000
_MAX_SOURCES = 100_000


def _limit(value: int | None, default: int, label: str) -> int:
    if value is None:
        return default
    if type(value) is not int or value < 1:
        raise IngestError(f"{label} must be a positive integer.")
    return value


def _missing(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _text(value, field: str, *, integer=False) -> str:
    if integer and type(value) is int:
        value = str(value)
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > _MAX_FIELD
        or not value.isprintable()
    ):
        raise IngestError(f"Invalid or missing {field}.")
    return value.strip()


def _id(value, field: str) -> str:
    token = _text(value, field, integer=True)
    if (
        not token[0].isalnum()
        or not all(c.isalnum() or c in " +._:-" for c in token)
        or ".." in token
    ):
        raise IngestError(
            f"Invalid {field}. Use a plain identifier beginning with a letter or digit."
        )
    return token


def _number(value, field: str, *, allow_missing=False) -> float:
    if allow_missing and (
        _missing(value) or (isinstance(value, str) and value.strip().lower() == "nan")
    ):
        return math.nan
    if isinstance(value, str):
        if len(value) > 64 or not re.fullmatch(
            r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", value.strip()
        ):
            raise IngestError(f"{field} must be a finite number.")
    elif type(value) not in (float, int):
        raise IngestError(f"{field} must be a finite number.")
    result = float(value)
    if not math.isfinite(result) and not (allow_missing and math.isnan(result)):
        raise IngestError(f"{field} must be a finite number.")
    return result


def _mask(value) -> int:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value.strip()):
        value = int(value)
    if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
        raise IngestError(
            "quality must be an unsigned 32-bit integer, with 0 meaning usable."
        )
    return value


def _source(row: dict, *, roster=False) -> Source:
    source_id = _id(row["source_id"], "source_id")
    coords = {k: _number(row[k], k) for k in _COORDS if not _missing(row.get(k))}
    if (coords or roster) and coords.keys() != _COORDS:
        raise IngestError("Provide both ra_deg and dec_deg in ICRS degrees.")
    meta = {
        k: _number(row[k], k) for k in _STELLAR | _MOTION if not _missing(row.get(k))
    }
    if any(meta.get(k, 1) <= 0 for k in ("mass_solar", "radius_solar")):
        raise IngestError("Stellar mass and radius must be positive.")
    if "ref_epoch" in meta and not 1800 <= meta["ref_epoch"] <= 2200:
        raise IngestError("ref_epoch must be a Julian year between 1800 and 2200.")
    if ("pmra_masyr" in meta or "pmdec_masyr" in meta) and not _MOTION <= meta.keys():
        raise IngestError(
            "Proper motion requires ref_epoch, pmra_masyr and pmdec_masyr."
        )
    if not coords and meta.keys() & _MOTION:
        raise IngestError("An astrometric epoch or proper motion requires coordinates.")
    # Original table detector positions are one-based reference measurements,
    # not zero-based positions in a new exposure.
    if roster:
        for key, out_key in (
            ("field", "field"),
            ("detector", "detector"),
            ("q", "reference_q"),
            ("x_px", "reference_x_1based_px"),
            ("y_px", "reference_y_1based_px"),
        ):
            if not _missing(row.get(key)):
                value = _number(row[key], key)
                if key in {"field", "detector"}:
                    if (
                        not value.is_integer()
                        or value < 1
                        or (key == "detector" and value > 18)
                    ):
                        raise IngestError(f"Invalid reference {key}.")
                    value = int(value)
                meta[out_key] = value
    return Source(source_id, metadata=meta, **coords)


def _combine_source(first: Source, other: Source) -> Source:
    if first.source_id != other.source_id:
        raise IngestError("Cannot combine observations for different source IDs.")
    if first.ra_deg is not None and other.ra_deg is not None:
        if (first.ra_deg, first.dec_deg) != (other.ra_deg, other.dec_deg):
            raise IngestError("Conflicting coordinates for the same source ID.")
    # Provenance may differ across input files. Never silently change stellar
    # or astrometric inputs on which the physical interpretation depends.
    for key in first.metadata.keys() & other.metadata.keys() & (_STELLAR | _MOTION):
        if first.metadata[key] != other.metadata[key]:
            raise IngestError(f"Conflicting {key} for the same source ID.")
    chosen = first if first.ra_deg is not None else other
    return replace(chosen, metadata={**other.metadata, **first.metadata})


def file_digest(path: Path, cancel: Cancel = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            if cancel:
                cancel()
            digest.update(block)
    return digest.hexdigest()


def _csv_records(stream, digest, size_limit: int) -> Iterator[tuple[int, list[str]]]:
    lineno = 0
    while raw := stream.readline(_MAX_LINE + 1):
        lineno += 1
        if len(raw) > _MAX_LINE or stream.tell() > size_limit:
            raise IngestError(f"CSV size limit exceeded at line {lineno}.")
        digest.update(raw)
        if raw.isspace():
            continue
        try:
            line = raw.decode("utf-8-sig" if lineno == 1 else "utf-8", errors="strict")
            values = next(csv.reader([line], strict=True))
        except (csv.Error, UnicodeError) as exc:
            raise IngestError(f"Malformed UTF-8 CSV at line {lineno}.") from exc
        if len(values) > _MAX_COLUMNS or any(
            len(v) > _MAX_FIELD or "\x00" in v or "\r" in v or "\n" in v for v in values
        ):
            raise IngestError(f"Invalid or oversized field at CSV line {lineno}.")
        yield lineno, values


def _schema(header: Sequence[str], mapping, defaults, roster, audit) -> dict[str, str]:
    if (
        not header
        or len(header) > _MAX_COLUMNS
        or any(not x or not x.isprintable() or len(x) > _MAX_FIELD for x in header)
    ):
        raise IngestError("Missing, invalid or oversized column name.")
    if len(set(header)) != len(header):
        raise IngestError("Duplicate column names.")
    known = set(header)
    required = _COORDS | {"source_id"} if roster else _REQUIRED
    allowed = _SOURCE if roster else _ALLOWED
    if roster and _REHEARSAL["source_id"] in known:
        mapping = _REHEARSAL
        allowed = _SOURCE | _REHEARSAL_INFO
    if not isinstance(mapping, Mapping) or not isinstance(defaults, Mapping):
        raise IngestError("mapping and defaults must be dictionaries.")
    if not mapping.keys() <= allowed or not defaults.keys() <= _CONSTANTS:
        raise IngestError("Unknown mapped field or unsupported constant.")
    if any(not isinstance(k, str) or k not in known for k in mapping.values()):
        raise IngestError("A mapped column does not exist.")
    columns = {
        k: mapping.get(k, k) for k in sorted(allowed) if k in mapping or k in known
    }
    if len(set(columns.values())) != len(columns) or columns.keys() & defaults.keys():
        raise IngestError(
            "Ambiguous field mapping or constant overriding a data column."
        )
    missing = required - columns.keys() - defaults.keys()
    if missing:
        raise IngestError(
            "Missing required columns " + ", ".join(sorted(missing)) + "."
        )
    ignored = sorted(known - set(columns.values()))
    if ignored and (roster or not mapping):
        raise IngestError(
            "Unexpected columns. Use the published template or an explicit column mapping."
        )
    audit.update(columns=columns, defaults=dict(defaults), ignored_columns=ignored)
    return columns


def _records(
    path: Path,
    *,
    roster: bool,
    csv_only: bool,
    mapping: Mapping,
    defaults: Mapping,
    cancel: Cancel,
    audit: dict,
) -> Iterator[tuple[int, dict]]:
    if csv_only and (mapping or defaults):
        raise IngestError(
            "CSV uploads require explicit values and standard column names."
        )
    if not path.is_file():
        raise IngestError("A local regular file is required.")
    csv_limit = (256 * 1024 if roster else 8 * 1024**2) if csv_only else 16 * 1024**3
    if csv_only or path.suffix.lower() == ".csv":
        if path.stat().st_size > csv_limit:
            raise IngestError("CSV size limit exceeded.")
        digest = hashlib.sha256()
        audit["format"] = "csv"
        with path.open("rb") as stream:
            records = _csv_records(stream, digest, csv_limit)
            _, header = next(records, (0, []))
            header = [v.strip() for v in header]
            columns = _schema(header, mapping, defaults, roster, audit)
            projection = [(key, header.index(name)) for key, name in columns.items()]
            for number, values in records:
                if len(values) != len(header):
                    raise IngestError(f"Wrong number of fields at CSV line {number}.")
                yield number, {**defaults, **{k: values[i] for k, i in projection}}
        audit["sha256"] = digest.hexdigest()
        return
    if path.suffix.lower() != ".parquet":
        raise IngestError("Expected a local .csv or .parquet table.")

    import pyarrow as pa
    import pyarrow.parquet as pq

    audit.update(format="parquet", sha256=file_digest(path, cancel))
    try:
        with pq.ParquetFile(
            path,
            thrift_string_size_limit=16 * 1024**2,
            thrift_container_size_limit=100_000,
        ) as table:
            columns = _schema(
                table.schema_arrow.names, mapping, defaults, roster, audit
            )
            for key, name in columns.items():
                dtype = table.schema_arrow.field(name).type
                if pa.types.is_dictionary(dtype):
                    # Categorical passbands are scalar after Arrow decoding.
                    dtype = dtype.value_type
                if not (
                    pa.types.is_integer(dtype)
                    or pa.types.is_floating(dtype)
                    or pa.types.is_string(dtype)
                    or pa.types.is_large_string(dtype)
                    or (pa.types.is_null(dtype) and key not in _REQUIRED)
                ):
                    raise IngestError(f"{key} must be a scalar text or numeric column.")
                if (
                    key in {"time", "ra_deg", "dec_deg"}
                    and pa.types.is_floating(dtype)
                    and dtype.bit_width < 64
                ):
                    raise IngestError(f"{key} needs at least float64 precision.")
            number = 0
            for batch in table.iter_batches(
                batch_size=4096, columns=list(columns.values())
            ):
                projected = batch.to_pydict()
                for values in zip(
                    *(projected[k] for k in columns.values()), strict=True
                ):
                    number += 1
                    yield (
                        number,
                        {**defaults, **dict(zip(columns, values, strict=True))},
                    )
    except (pa.ArrowException, OSError) as exc:
        raise IngestError("Invalid or unreadable Parquet table.") from exc


def read_sources(
    path: str | Path, *, limit: int | None = None, csv_only: bool = False
) -> list[Source]:
    """Read unique sky positions, preserving identifiers as strings."""
    maximum = _limit(limit, _MAX_SOURCES, "limit")
    if csv_only:
        maximum = min(maximum, 1000)
    result = []
    seen = set()
    audit = {}
    for number, row in _records(
        Path(path),
        roster=True,
        csv_only=csv_only,
        mapping={},
        defaults={},
        cancel=None,
        audit=audit,
    ):
        if len(result) >= maximum:
            raise IngestError(f"Source count exceeds the limit of {maximum}.")
        try:
            source = _source(row, roster=True)
            if source.source_id in seen:
                raise IngestError("Duplicate source_id.")
        except ValueError as exc:
            raise IngestError(f"Source record {number}. {exc}") from exc
        seen.add(source.source_id)
        result.append(source)
    if not result:
        raise IngestError("No sources in the table.")
    return [
        replace(s, metadata={**s.metadata, "roster_sha256": audit["sha256"]})
        for s in result
    ]


@dataclass
class _Group:
    index: int
    source: Source
    system: str
    kind: str
    unit: str
    count: int = 0
    band_width: int = 1
    id_width: int = 0


def _measurement(
    row: dict, groups: dict[str, _Group], extras: Sequence[str], max_sources: int
) -> tuple:
    source = _source(row)
    system = _text(row["time_system"], "time_system")
    if system not in TIME_SYSTEMS:
        raise IngestError(
            "Unknown time_system. Use absolute days with an explicit time scale."
        )
    time = _number(row["time"], "time")
    low, high = (0, 1_000_000) if system.startswith("MJD") else (2_000_000, 3_000_000)
    if not low <= time < high:
        raise IngestError(
            "time is outside the absolute date range for time_system. Check JD versus MJD."
        )
    band = _text(row["band"], "band")
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.+_'-]{0,63}", band):
        raise IngestError("Invalid band name.")
    kind = (
        "direct"
        if _missing(row.get("flux_kind"))
        else _text(row["flux_kind"], "flux_kind")
    )
    unit = (
        "arbitrary"
        if _missing(row.get("flux_unit"))
        else _text(row["flux_unit"], "flux_unit")
    )
    if kind not in ("direct", "difference"):
        raise IngestError("flux_kind must be direct or difference.")
    if unit not in _UNITS:
        raise IngestError("Unsupported flux_unit. Use linear flux and matching errors.")
    quality = _mask(row["quality"])
    seconds = _number(row["exposure_s"], "exposure_s")
    if seconds <= 0:
        raise IngestError("exposure_s must be positive.")
    flux = _number(row["flux"], "flux", allow_missing=bool(quality))
    error = _number(row["error"], "error", allow_missing=bool(quality))
    if not quality and error <= 0:
        raise IngestError("Usable measurements require a positive error.")
    reference = _number(row.get("reference_flux"), "reference_flux", allow_missing=True)
    if math.isfinite(reference) and kind != "difference":
        raise IngestError("reference_flux is only valid for difference fluxes.")
    exposure_id = (
        None
        if _missing(row.get("exposure_id"))
        else _id(row["exposure_id"], "exposure_id")
    )
    aux = [_number(row[k], k, allow_missing=True) for k in extras]
    group = groups.get(source.source_id)
    if group is None:
        if len(groups) >= max_sources:
            raise IngestError(f"Source count exceeds the limit of {max_sources}.")
        group = groups[source.source_id] = _Group(
            len(groups), source, system, kind, unit
        )
    else:
        if (system, kind, unit) != (group.system, group.kind, group.unit):
            raise IngestError(
                "Mixed time_system, flux_kind or flux_unit for one source."
            )
        if source != group.source:
            group.source = _combine_source(group.source, source)
    if group.count and bool(group.id_width) != bool(exposure_id):
        raise IngestError("Incomplete exposure_id values for one source.")
    group.count += 1
    group.band_width = max(group.band_width, len(band))
    group.id_width = max(group.id_width, len(exposure_id or ""))
    return (
        group.index,
        time,
        flux,
        error,
        band,
        seconds,
        quality,
        reference,
        exposure_id,
        *aux,
    )


def _same(a, b) -> bool:
    return bool(a == b or (a != a and b != b))  # Includes two masked NaNs.


def _deduplicate(curve: LightCurve) -> LightCurve:
    """One independent measurement per source, exposure and passband."""
    # LightCurve has already sorted rows. Only the current instant can
    # collide on time and band, but an ID can repeat at any later time.
    epochs: dict[str, int] = {}
    ids: dict[str, int] = {}
    keep = np.ones(curve.time.size, dtype=bool)
    fields = [curve.flux, curve.error, curve.exposure_s, curve.quality]
    if curve.reference_flux is not None:
        fields.append(curve.reference_flux)
    for i, (time, band) in enumerate(zip(curve.time, curve.band, strict=True)):
        if i and time != curve.time[i - 1]:
            epochs.clear()
        exp = str(curve.exposure_id[i]) if curve.exposure_id is not None else ""
        other = epochs.setdefault(band, i)
        if exp and ids.setdefault(exp, other) != other:
            raise IngestError("One exposure_id identifies different dates or bands.")
        if i == other:
            continue
        if exp and curve.exposure_id[other] and exp != curve.exposure_id[other]:
            raise IngestError("Different exposure IDs at the same time and band.")
        if any(not _same(v[i], v[other]) for v in fields):
            raise IngestError(
                "Conflicting duplicate measurement at the same time and band."
            )
        # Both callers construct fresh, private arrays. On an identical repeat
        # keep any additional identifiers and diagnostics supplied on either row.
        if exp:
            curve.exposure_id[other] = exp
        for values in curve.extras.values():
            a, b = values[i], values[other]
            if _same(a, b) or a != a:
                continue
            if b == b:
                raise IngestError(
                    "Conflicting diagnostics for a duplicate measurement."
                )
            values[other] = a
        keep[i] = False
    return curve if keep.all() else curve.subset(keep)


def merge_curves(curves: Sequence[LightCurve]) -> LightCurve:
    """Append compatible observations, rejecting revisions that require review."""
    if not curves:
        raise IngestError("At least one light curve is required.")
    first = curves[0]
    source = first.source
    contributions = []
    for curve in curves:
        source = _combine_source(source, curve.source)
        if (
            curve.time_system != first.time_system
            or curve.flux_kind != first.flux_kind
            or (curve.reference_flux is None) != (first.reference_flux is None)
            or curve.metadata.get("flux_unit") != first.metadata.get("flux_unit")
        ):
            raise IngestError(
                "Incompatible time system, flux kind, reference availability or flux unit."
            )
        if curve.metadata.get("origin") == "merged" and curve.metadata.get("inputs"):
            contributions.extend(curve.metadata["inputs"])
        else:
            contributions.append(
                {
                    "rows": len(curve.time),
                    "sha256": curve.metadata.get("input_sha256"),
                    "manifest_sha256": curve.metadata.get("manifest_sha256"),
                    "origin": curve.metadata.get("origin"),
                }
            )

    def join(key):
        return np.concatenate([getattr(curve, key) for curve in curves])

    ids = None
    if any(curve.exposure_id is not None for curve in curves):
        ids = np.concatenate(
            [
                curve.exposure_id
                if curve.exposure_id is not None
                else np.full(curve.time.size, "")
                for curve in curves
            ]
        )
    extras = {}
    for key in set().union(*(c.extras for c in curves)):
        columns = [c.extras.get(key) for c in curves]
        if any(a is None for a in columns) and any(
            a is not None and a.dtype.kind in "US" for a in columns
        ):
            raise IngestError("Incompatible text diagnostics.")
        extras[key] = np.concatenate(
            [
                a if a is not None else np.full(c.time.size, np.nan)
                for c, a in zip(curves, columns, strict=True)
            ]
        )
    meta = {"origin": "merged", "inputs": contributions}
    if "flux_unit" in first.metadata:
        meta["flux_unit"] = first.metadata["flux_unit"]
    combined = LightCurve(
        source,
        join("time"),
        join("flux"),
        join("error"),
        join("band"),
        join("exposure_s"),
        join("quality"),
        first.time_system,
        first.flux_kind,
        join("reference_flux") if first.reference_flux is not None else None,
        meta,
        ids,
        extras,
    )
    result = _deduplicate(combined)
    result.metadata["duplicate_rows"] = combined.time.size - result.time.size
    return result


def _read_group(
    db, group: _Group, extras: Sequence[str], evidence: dict, cancel: Cancel
) -> LightCurve:
    data = db.execute(
        "SELECT * FROM observations WHERE star = ? ORDER BY rowid", (group.index,)
    )
    n = group.count
    t, f, e, seconds, reference = (np.empty(n) for _ in range(5))
    band = np.empty(n, dtype=f"U{group.band_width}")
    quality = np.empty(n, dtype=np.uint32)
    ids = np.empty(n, dtype=f"U{group.id_width}") if group.id_width else None
    auxiliary = {k: np.empty(n) for k in extras}
    columns = (
        None,
        t,
        f,
        e,
        band,
        seconds,
        quality,
        reference,
        ids,
        *auxiliary.values(),
    )
    offset = 0
    while batch := data.fetchmany(4096):
        if offset and cancel:
            cancel()
        for out, values in zip(columns, zip(*batch, strict=True), strict=True):
            if out is not None:
                out[offset : offset + len(batch)] = values
        offset += len(batch)
    if np.isfinite(reference).any():
        if not np.isfinite(reference[quality == 0]).all():
            raise IngestError(
                "Incomplete reference_flux for usable observations of one source."
            )
    else:
        reference = None
    curve = LightCurve(
        group.source,
        t,
        f,
        e,
        band,
        seconds,
        quality,
        group.system,
        group.kind,
        reference,
        {**evidence, "flux_unit": group.unit},
        ids,
        auxiliary,
    )
    result = _deduplicate(curve)
    result.metadata["duplicate_rows"] = group.count - result.time.size
    return result


def iter_curves(
    path: str | Path,
    *,
    mapping: Mapping[str, str] | None = None,
    defaults: Mapping | None = None,
    max_sources: int | None = None,
    max_rows: int | None = None,
    csv_only: bool = False,
    cancel: Cancel = None,
    progress: Progress = None,
    audit: dict | None = None,
) -> Iterator[LightCurve]:
    """Yield one sorted curve per source, in order of first appearance.

    A CLI mapping uses canonical names as keys and input column names as values.
    Defaults supply explicit constants for absent fields. No convention from a
    future survey release is inferred. CSV uploads disable mapping and defaults.
    """
    maximum = _limit(max_sources, _MAX_SOURCES, "max_sources")
    row_limit = _limit(max_rows, _MAX_ROWS, "max_rows")
    if csv_only:
        maximum = min(maximum, 1000)
        row_limit = min(row_limit, 250_000)
    groups: dict[str, _Group] = {}
    audit = {} if audit is None else audit
    audit.update(
        complete=False, input_rows=0, sources=0, duplicate_rows=0, rows=0, usable=0
    )
    if cancel:
        cancel()
    if progress:
        progress("Validating observation table")
    records = _records(
        Path(path),
        roster=False,
        csv_only=csv_only,
        mapping={} if mapping is None else mapping,
        defaults={} if defaults is None else defaults,
        cancel=cancel,
        audit=audit,
    )
    # An unnamed temporary SQLite database is private and removed on close.
    # Only fixed numeric column indices enter the SQL, never user input.
    with closing(sqlite3.connect("")) as db, closing(records):
        batch = []
        for number, row in records:
            count = audit["input_rows"] + 1
            if count > row_limit:
                raise IngestError(
                    f"Observation count exceeds the limit of {row_limit}."
                )
            if count == 1:
                extras = sorted(_EXTRA & row.keys())
                fields = ["star INTEGER"] + [f"v{i}" for i in range(8 + len(extras))]
                db.execute(f"CREATE TABLE observations ({','.join(fields)})")
                statement = (
                    "INSERT INTO observations VALUES ("
                    + ",".join("?" for _ in fields)
                    + ")"
                )
            try:
                batch.append(_measurement(row, groups, extras, maximum))
            except (ValueError, OverflowError) as exc:
                raise IngestError(f"Observation record {number}. {exc}") from exc
            audit["input_rows"] = count
            if len(batch) >= 2048:
                if cancel:
                    cancel()
                db.executemany(statement, batch)
                batch.clear()
                if progress and count % 16384 == 0:
                    progress(f"Validated {count:,} observation records")
        if not groups:
            raise IngestError("No observations in the table.")
        if (
            csv_only
            and sum(g.count * (g.id_width + g.band_width) for g in groups.values())
            > 16 * 1024**2
        ):
            raise IngestError(
                "Expanded filter and exposure identifiers exceed the CSV upload limit."
            )
        if batch:
            db.executemany(statement, batch)
        if cancel:
            cancel()
        db.execute("CREATE INDEX by_source ON observations(star)")
        audit["sources"] = len(groups)
        evidence = {
            "origin": "imported",
            "input_format": audit["format"],
            "input_sha256": audit["sha256"],
            "columns": audit["columns"],
            "defaults": audit["defaults"],
        }
        for i, group in enumerate(groups.values()):
            if i % 64 == 0 and cancel:
                cancel()
            if progress and i % 256 == 0:
                progress(f"Reading source {i + 1:,} of {len(groups):,}")
            curve = _read_group(db, group, extras, evidence, cancel)
            audit["duplicate_rows"] += curve.metadata["duplicate_rows"]
            audit["rows"] += curve.time.size
            audit["usable"] += int(curve.valid.sum())
            yield curve
        audit["complete"] = True
