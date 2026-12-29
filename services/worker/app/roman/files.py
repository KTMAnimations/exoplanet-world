"""Atomic work products with no pickle, shell interpolation or user-specified file names."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from .models import LightCurve, Source, json_safe

RUN_ID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
RESULT_ID = re.compile(r"[0-9a-f]{24}")


def encoded(data) -> bytes:
    return json.dumps(
        json_safe(data),
        separators=(",", ":"),
        allow_nan=False,
        sort_keys=True,
        ensure_ascii=False,
    ).encode()


def digest(data) -> str:
    return hashlib.sha256(encoded(data)).hexdigest()


def file_sha(path: Path) -> str:
    with path.open("rb") as fd:
        return hashlib.file_digest(fd, "sha256").hexdigest()


@contextmanager
def temporary(path: Path, *, sync: bool = False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".saving-", delete=False
    ) as stream:
        tmp = Path(stream.name)
        try:
            yield stream
            stream.flush()
            if sync:
                os.fsync(stream.fileno())
            stream.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def save(path: Path, data, *, sync: bool = False) -> None:
    with temporary(path, sync=sync) as fh:
        fh.write(encoded(data))


def read(path: Path):
    return json.loads(path.read_bytes())


def optional(path: Path, default=None):
    try:
        return read(path)
    except FileNotFoundError:
        return default


@contextmanager
def lock(path: Path, *, wait: bool = True):
    # A file lock is released on crash or termination, including during deploys.
    import fcntl

    with path.open("a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def source_key(source_id: str) -> str:
    return hashlib.sha256(source_id.encode()).hexdigest()[:16]


def revision_dir(path: Path, revision: int) -> Path:
    if not (1 <= revision <= 0xFFFFFF):
        raise ValueError("Invalid Roman revision.")
    return path / f"r{revision:06x}"


def source_path(rev: Path, key: str) -> Path:
    if not re.fullmatch("[0-9a-f]{16}", key):
        raise ValueError("Invalid Roman source key.")
    return rev / "sources" / key[:2] / key


def result_id(revision: int, source_id: str, index: int) -> str:
    if not (0 <= index <= 255):
        raise ValueError("Too many signals on one target.")
    return f"{revision:06x}{source_key(source_id)}{index:02x}"


def save_curve(path: Path, curve: LightCurve) -> None:
    fields = (
        "time",
        "flux",
        "error",
        "band",
        "exposure_s",
        "quality",
        "reference_flux",
        "exposure_id",
    )
    arrays = {
        name: getattr(curve, name)
        for name in fields
        if getattr(curve, name) is not None
    }
    meta = {
        "source": curve.source,
        "time_system": curve.time_system,
        "flux_kind": curve.flux_kind,
        "metadata": curve.metadata,
        "columns": list(curve.extras),
    }
    arrays["header"] = np.frombuffer(encoded(meta), dtype=np.uint8)
    for i, values in enumerate(curve.extras.values()):
        arrays[f"x{i}"] = values
    with temporary(path) as stream:
        np.savez_compressed(stream, **arrays)


def load_curve(path: Path) -> LightCurve:
    with np.load(path, allow_pickle=False) as saved:
        meta = json.loads(saved["header"].tobytes())
        columns = meta.pop("columns")
        extras = {name: saved[f"x{i}"] for i, name in enumerate(columns)}
        arrays = {
            name: saved[name]
            for name in saved.files
            if name not in {"header", "valid"} and not name.startswith("x")
        }
    return LightCurve(
        source=Source(**meta.pop("source")), extras=extras, **meta, **arrays
    )


def record(path: Path, rid: str) -> tuple[Path, dict, dict]:
    if not RESULT_ID.fullmatch(rid) or rid[:6] == "000000":
        raise FileNotFoundError("Unknown Roman result.")
    rev = revision_dir(path, int(rid[:6], 16))
    base = source_path(rev, rid[6:22])
    data = read(base.with_suffix(".json"))
    index = int(rid[22:], 16)
    if index >= len(data["results"]) or data["results"][index]["summary"]["id"] != rid:
        raise FileNotFoundError("Unknown Roman result.")
    return rev, data, data["results"][index]


def summary(brief: dict, review: dict | None, extra: dict | None) -> dict:
    enriched = extra or {}
    return {
        **brief,
        "review": review or {"decision": "unreviewed", "note": ""},
        "catalog_status": (enriched.get("catalogs") or {}).get("status"),
        "localization_status": (enriched.get("localization") or {}).get("status"),
    }


def sorted_ledger(rows: list[dict]) -> list[dict]:
    # One evidence statistic per signal family. S/N is a triage aid, not a probability.
    return sorted(
        rows,
        key=lambda row: (
            row["kind"] in {"no_signal", "failed"},
            -(row["snr"] or 0.0),
            row["source_id"],
            row["id"],
        ),
    )


def ledger(rev: Path) -> list[dict]:
    rows = optional(rev / "index.json", [])
    decisions = optional(rev / "reviews.json", {})
    statuses = optional(rev / "statuses.json", {})
    return [
        {
            **row,
            "review": decisions.get(row["id"], {"decision": "unreviewed", "note": ""}),
            **statuses.get(row["id"], {}),
        }
        for row in rows
    ]
