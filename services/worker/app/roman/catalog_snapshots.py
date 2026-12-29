"""Explicit, local-only crossmatch inputs. Never resolve a user-supplied URL."""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path

from .catalog_ogle import PUBLIC as OGLE
from .catalog_sources import REFERENCES, age_days, digest, number
from .models import identifier

_MAX_BYTES = 32 * 1024**2
_MAX_ROWS = 100_000
_CLASSES = {
    "planet",
    "candidate",
    "false_positive",
    "eclipsing_binary",
    "microlensing",
    "microlensing_anomaly",
    "star",
    "variable",
}
_STRINGS = {
    "name",
    "classification",
    "time_system",
    "band",
    "disposition",
    "host_name",
    "method",
    "source_id",
    "variable_class",
    "bibcode",
}
_NUMBERS = {
    "ra_deg",
    "dec_deg",
    "ref_epoch",
    "pmra_masyr",
    "pmdec_masyr",
    "period_days",
    "epoch",
    "period_err_days",
    "epoch_err_days",
    "duration_hours",
    "depth",
    "t_e_days",
    "f146_mag",
    "g_mag",
    "ruwe",
    "radius_solar",
    "logg",
}
_ENVELOPE = {"catalog", "retrieved_at", "reference"}
_LOCAL_SCHEMA = "roman-local-catalog-v1"


def _clean_row(record: dict) -> dict:
    if not isinstance(record, dict) or set(record).difference(_STRINGS | _NUMBERS):
        raise ValueError("Unexpected local catalog column")
    if not {"name", "classification", "ra_deg", "dec_deg"} <= record.keys():
        raise ValueError("Expected name, classification, ra_deg and dec_deg")
    row = {}
    for key, value in record.items():
        if value is None or value == "":
            continue
        if key in _STRINGS:
            row[key] = identifier(str(value), key)
        else:
            value = number(value)
            if value is not None:
                row[key] = value
    if row.get("classification") not in _CLASSES or not row.get("name"):
        raise ValueError("Invalid local catalog name or classification")
    if not (0 <= row.get("ra_deg", -1) < 360 and -90 <= row.get("dec_deg", -91) <= 90):
        raise ValueError("Invalid ICRS position in local catalog")
    if ("pmra_masyr" in row) != ("pmdec_masyr" in row) or (
        "pmra_masyr" in row and "ref_epoch" not in row
    ):
        raise ValueError("Proper motion requires both components and ref_epoch")
    if "ref_epoch" in row and not 1800 <= row["ref_epoch"] <= 2200:
        raise ValueError("Expected ref_epoch in Julian years")
    for key in ("period_days", "duration_hours", "t_e_days", "radius_solar"):
        if key in row and not 1e-10 < row[key] < 1e10:
            raise ValueError(f"Invalid {key}")
    for key in ("period_err_days", "epoch_err_days"):
        if key in row and not 0 <= row[key] < 1e10:
            raise ValueError(f"Invalid {key}")
    if "depth" in row and not 0 <= row["depth"] <= 1:
        raise ValueError("Expected fractional depth from 0 to 1")
    if "epoch" in row:
        system = row.get("time_system", "").upper().replace("-", "_")
        if system not in {
            "BJD_TDB",
            "BJD_TCB",
            "BJD_UTC",
            "BJD",
            "MJD_UTC",
            "MJD_TDB",
            "JD_UTC",
            "JD_TDB",
            "HJD",
            "HJD_UTC",
            "HJD_TDB",
            "UNSPECIFIED",
        }:
            raise ValueError("Supply an explicit time_system for epoch")
        row["time_system"] = system
        jd = row["epoch"] + (2400000.5 if system.startswith("MJD") else 0)
        if not 2300000 <= jd <= 2600000:
            raise ValueError("Expected absolute epoch in the specified system")
    return row


def local_snapshot(bundle: dict) -> dict:
    """Create or verify a canonical snapshot, including all metadata in its digest."""
    if (
        not isinstance(bundle, dict)
        or not isinstance(bundle.get("rows"), list)
        or len(bundle["rows"]) > _MAX_ROWS
    ):
        raise ValueError("Expected a bounded list of local catalog rows")
    if set(bundle).difference(
        _ENVELOPE | {"schema", "sha256", "rows", "center", "original_sha256"}
    ):
        raise ValueError("Unexpected local snapshot metadata")
    if bundle.get("schema", _LOCAL_SCHEMA) != _LOCAL_SCHEMA:
        raise ValueError("Unknown snapshot schema")
    name = identifier(bundle.get("catalog"), "catalog", 100)
    if name in REFERENCES or name in OGLE:
        raise ValueError("Local snapshots must have their own catalog name")
    normalized = dict(
        schema=_LOCAL_SCHEMA,
        catalog=name,
        rows=[_clean_row(row) for row in bundle["rows"]],
    )
    for key in ("retrieved_at", "reference", "original_sha256"):
        if bundle.get(key):
            normalized[key] = identifier(bundle[key], key, 512)
    if "retrieved_at" in normalized:
        stamp = datetime.fromisoformat(normalized["retrieved_at"])
        if stamp.tzinfo is None:
            raise ValueError("retrieved_at needs a UTC offset")
    if "center" in bundle:
        normalized["center"] = bundle["center"]
    checksum = digest(normalized)
    if "sha256" in bundle and checksum != bundle["sha256"]:
        raise ValueError("Local snapshot checksum mismatch")
    return dict(normalized, sha256=checksum)


def _flat_snapshot(rows: list) -> dict:
    if not rows:
        raise ValueError("Empty flat catalog has no identity. Use a JSON envelope.")
    envelope = {}
    for key in _ENVELOPE:
        values = {str(row.pop(key, "") or "") for row in rows}
        if len(values) != 1:
            raise ValueError(f"Use one {key} per file")
        if value := values.pop():
            envelope[key] = value
    return local_snapshot(dict(envelope, rows=rows))


def load_snapshot(path: Path) -> dict:
    """Read an operator-selected JSON, flat CSV or flat Parquet file without network access."""
    path = Path(path)
    if not path.is_file() or path.stat().st_size > _MAX_BYTES:
        raise ValueError("Expected a local catalog file no larger than 32 MiB")
    ext = path.suffix.lower()
    if ext == ".json":
        data = json.loads(path.read_bytes())
        if isinstance(data, dict) and data.get("catalog") in set(REFERENCES) | OGLE:
            if digest({k: v for k, v in data.items() if k != "sha256"}) != data.get(
                "sha256"
            ):
                raise ValueError("Public catalog checksum mismatch")
            return data  # exact query identity is checked again at use
        return local_snapshot(data)
    if ext == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, strict=True)
            header = reader.fieldnames or []
            if len(set(header)) != len(header) or len(header) > len(
                _NUMBERS | _STRINGS | _ENVELOPE
            ):
                raise ValueError("Unexpected or duplicate catalog column")
            rows = []
            for row in reader:
                if len(rows) >= _MAX_ROWS or None in row or None in row.values():
                    raise ValueError("Malformed or oversize local catalog")
                rows.append(row)
            return _flat_snapshot(rows)
    if ext == ".parquet":
        import pyarrow.parquet as pq

        with pq.ParquetFile(path) as file:
            md = file.metadata
            if md.num_rows > _MAX_ROWS or md.num_columns > len(
                _NUMBERS | _STRINGS | _ENVELOPE
            ):
                raise ValueError("Oversize local catalog")
            if (
                sum(md.row_group(i).total_byte_size for i in range(md.num_row_groups))
                > _MAX_BYTES
            ):
                raise ValueError("Oversize uncompressed local catalog")
            return _flat_snapshot(file.read().to_pylist())
    raise ValueError("Catalog file must be JSON, CSV or Parquet")


def local_evidence(
    bundle: dict, selected: list[dict], center: list, now: datetime
) -> tuple[dict, dict]:
    """Keep unrelated fields out of the evidence while retaining the full-input fingerprint."""
    if bundle.get("center", center) != center:
        raise ValueError(
            "Replay cutout belongs to a different position or observation epoch"
        )
    cutout = {k: v for k, v in bundle.items() if k not in ("rows", "sha256")}
    cutout.update(
        center=center,
        rows=selected,
        original_sha256=bundle.get("original_sha256", bundle["sha256"]),
    )
    cutout["sha256"] = digest(cutout)
    age = age_days(cutout, now)
    status = "undated" if age is None else "stale" if age > 1 or age < -0.005 else "ok"
    check = {k: v for k, v in cutout.items() if k != "rows"}
    check.update(
        rows=len(selected), age_days=age, ttl_days=1, origin="local", status=status
    )
    return cutout, check
