"""Read-only, hash-bound per-frame transport for disk-backed browser LCO runs.

The transport retains the native importer's original manifests and FITS bytes.
It does not construct a ZIP, decode pixels, calibrate images or start a run.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import struct

VERSION = 1
KIND = "lco-directory"
PREFIX = b"exoplanet-lco-directory-v1\n"
MAX_METADATA_BYTES = 16 * 1024**2
MAX_FILES = 10_000
NAME = re.compile(r"[A-Za-z0-9-]+-e91\.fits\.fz", re.I)
SHA256 = re.compile(r"[a-f0-9]{64}")


def source_checksum(manifest: bytes, provenance: bytes) -> str:
    """Hash the exact metadata bytes, with unambiguous lengths and format tag."""
    digest = hashlib.sha256(PREFIX)
    for value in (manifest, provenance):
        digest.update(struct.pack(">Q", len(value)))
        digest.update(value)
    return digest.hexdigest()


def _metadata(path: Path) -> bytes:
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_METADATA_BYTES:
        raise ValueError("The saved LCO input manifest is unavailable or invalid. Restore the observation's inputs.")
    with path.open("rb") as stream:
        value = stream.read(MAX_METADATA_BYTES + 1)
    if len(value) > MAX_METADATA_BYTES:
        raise ValueError("The saved LCO input manifest is too large.")
    return value


def _frame(root: Path, record: dict) -> Path:
    dataset = root / "dataset"
    file = dataset / record["path"]
    if (dataset.is_symlink() or file.parent.is_symlink() or file.is_symlink()
            or not file.is_file() or not file.resolve().is_relative_to(dataset.resolve())
            or file.stat().st_size != record["bytes"]):
        raise ValueError("An original LCO frame is unavailable or changed. Restore the observation's inputs.")
    return file


def directory_source(root: Path, *, check_files: bool = True) -> dict:
    """Describe the native LCO directory, including every original frame hash.

    Per-frame requests check the selected file only. The initial manifest request
    checks complete directory membership; browser inspection checks it again
    after receiving and hash-verifying all original files.
    """
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("The observation inputs are unavailable.")
    raw_manifest = _metadata(root / "lco-source.json")
    raw_provenance = _metadata(root / "dataset" / "lco-provenance.json")
    try:
        manifest = json.loads(raw_manifest)
        provenance = json.loads(raw_provenance)
        selected, received = manifest["files"], provenance["files"]
        if (manifest.get("provider") != "lco" or not SHA256.fullmatch(manifest["id"])
                or provenance["id"] != manifest["id"]
                or not isinstance(selected, list) or not isinstance(received, list)
                or not 1 <= len(selected) == len(received) <= MAX_FILES):
            raise ValueError("The LCO manifests describe different input sequences.")
        records, paths = [], set()
        for index, (original, stored) in enumerate(zip(selected, received)):
            name = original["filename"]
            path = "science/" + name
            if (not NAME.fullmatch(name) or stored["id"] != original["id"]
                    or stored["path"] != path or path in paths
                    or type(stored["bytes"]) is not int or stored["bytes"] <= 0
                    or not SHA256.fullmatch(stored["sha256"])):
                raise ValueError("The LCO input provenance is invalid.")
            record = {"index": index, "path": path, "bytes": stored["bytes"], "sha256": stored["sha256"]}
            if check_files:
                _frame(root, record)
            paths.add(path)
            records.append(record)
        if check_files:
            dataset = root / "dataset"
            actual = {file.relative_to(dataset).as_posix() for file in dataset.rglob("*") if file.is_file()}
            if actual != paths | {"lco-provenance.json"}:
                raise ValueError("The saved LCO directory does not match its input provenance.")
        return {"version": VERSION, "kind": KIND,
                "source_sha256": source_checksum(raw_manifest, raw_provenance),
                "source_size": sum(record["bytes"] for record in records),
                "manifest_json": raw_manifest.decode("utf-8"),
                "provenance_json": raw_provenance.decode("utf-8"), "files": records}
    except (KeyError, TypeError, AttributeError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("The saved LCO input provenance is invalid.") from error


def input_file(root: Path, index: int, expected_source: str) -> tuple[Path, dict]:
    source = directory_source(root, check_files=False)
    if source["source_sha256"] != expected_source:
        raise ValueError("The LCO sequence changed during transfer. Reopen the observation.")
    if type(index) is not int or not 0 <= index < len(source["files"]):
        raise ValueError("Choose an original frame from this LCO sequence.")
    record = source["files"][index]
    return _frame(Path(root), record), record
