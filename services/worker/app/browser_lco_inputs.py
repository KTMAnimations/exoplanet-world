"""Read-only, hash-bound per-frame transport for disk-backed browser archive runs.

The transport retains the native importer's original manifests and FITS bytes.
It does not construct a ZIP, decode pixels, calibrate images or start a run.
"""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
import re
import stat
import struct

from .archive_providers import PROVIDERS, filename_pattern, frame_path, frame_role, provider_spec

VERSION = 1
KIND = PROVIDERS["lco"]["kind"]
PREFIX = PROVIDERS["lco"]["checksum_prefix"]
MAX_METADATA_BYTES = 16 * 1024**2
MAX_FILES = 10_000
NAME = filename_pattern("lco")
SHA256 = re.compile(r"[a-f0-9]{64}")


def source_checksum(manifest: bytes, provenance: bytes, *, provider="lco") -> str:
    """Hash the exact metadata bytes, with unambiguous lengths and format tag."""
    digest = hashlib.sha256(provider_spec(provider)["checksum_prefix"])
    for value in (manifest, provenance):
        digest.update(struct.pack(">Q", len(value)))
        digest.update(value)
    return digest.hexdigest()


def _metadata(path: Path) -> bytes:
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_METADATA_BYTES:
        raise ValueError("The saved archive input manifest is unavailable or invalid. Restore the observation's inputs.")
    with path.open("rb") as stream:
        value = stream.read(MAX_METADATA_BYTES + 1)
    if len(value) > MAX_METADATA_BYTES:
        raise ValueError("The saved archive input manifest is too large.")
    return value


def _frame(root: Path, record: dict) -> Path:
    dataset = root / "dataset"
    file = dataset / record["path"]
    if (dataset.is_symlink() or file.parent.is_symlink() or file.is_symlink()
            or not file.is_file() or not file.resolve().is_relative_to(dataset.resolve())
            or file.stat().st_size != record["bytes"]):
        raise ValueError("An original archive frame is unavailable or changed. Restore the observation's inputs.")
    return file


def directory_source(root: Path, *, check_files: bool = True, provider="lco") -> dict:
    """Describe a native archive directory, including every original frame hash.

    Each record's path is ``<role folder>/<filename>``. Providers that carry
    calibration frames also record each frame's role. Per-frame requests check
    the selected file only. The initial manifest request checks complete
    directory membership, calibration folders included; browser inspection
    checks it again after receiving and hash-verifying all original files.
    """
    spec = provider_spec(provider)
    name_pattern = filename_pattern(provider)
    roles = len(spec["roles"]) > 1
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("The observation inputs are unavailable.")
    raw_manifest = _metadata(root / spec["manifest"])
    raw_provenance = _metadata(root / "dataset" / spec["provenance"])
    try:
        manifest = json.loads(raw_manifest)
        provenance = json.loads(raw_provenance)
        selected, received = manifest["files"], provenance["files"]
        if (manifest.get("provider") != provider or not SHA256.fullmatch(manifest["id"])
                or provenance["id"] != manifest["id"]
                or not isinstance(selected, list) or not isinstance(received, list)
                or not 1 <= len(selected) == len(received) <= MAX_FILES):
            raise ValueError("The archive manifests describe different input sequences.")
        records, paths = [], set()
        for index, (original, stored) in enumerate(zip(selected, received)):
            name = original["filename"]
            role = frame_role(provider, original)
            path = frame_path(provider, original)
            if (not isinstance(name, str) or not name_pattern.fullmatch(name) or stored["id"] != original["id"]
                    or roles and stored.get("role", "science") != role
                    or stored["path"] != path or path in paths
                    or type(stored["bytes"]) is not int or stored["bytes"] <= 0
                    or not SHA256.fullmatch(stored["sha256"])):
                raise ValueError("The archive input provenance is invalid.")
            record = {"index": index, "path": path, "bytes": stored["bytes"], "sha256": stored["sha256"],
                      **({"role": role} if roles else {})}
            if check_files:
                _frame(root, record)
            paths.add(path)
            records.append(record)
        if check_files:
            dataset = root / "dataset"
            actual = {file.relative_to(dataset).as_posix() for file in dataset.rglob("*") if file.is_file()}
            if actual != paths | {spec["provenance"]}:
                raise ValueError("The saved archive directory does not match its input provenance.")
        return {"version": VERSION, "kind": spec["kind"],
                "source_sha256": source_checksum(raw_manifest, raw_provenance, provider=provider),
                "source_size": sum(record["bytes"] for record in records),
                "manifest_json": raw_manifest.decode("utf-8"),
                "provenance_json": raw_provenance.decode("utf-8"), "files": records}
    except (KeyError, TypeError, AttributeError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("The saved archive input provenance is invalid.") from error


def metadata_version(path: Path) -> tuple:
    info = path.lstat()
    if path.parent.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_METADATA_BYTES:
        raise ValueError("The saved archive input manifest is unavailable or invalid.")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _versions(root, provider):
    if root.is_symlink() or provider not in PROVIDERS:
        raise ValueError("The observation inputs are unavailable.")
    spec = PROVIDERS[provider]
    return metadata_version(root / spec["manifest"]), metadata_version(root / "dataset" / spec["provenance"])


@lru_cache(maxsize=4)
def _frame_index(root, provider, versions):
    source = directory_source(root, check_files=False, provider=provider)
    if _versions(root, provider) != versions:
        raise ValueError("The archive sequence changed during transfer. Reopen the observation.")
    return source["source_sha256"], source["files"], json.loads(source["manifest_json"])["id"]


def frame_index(root, provider):
    return _frame_index(root, provider, _versions(root, provider))


def input_file(root: Path, index: int, expected_source: str, *, provider="lco") -> tuple[Path, dict]:
    digest, files, _ = frame_index(Path(root), provider)
    if digest != expected_source:
        raise ValueError("The archive sequence changed during transfer. Reopen the observation.")
    if type(index) is not int or not 0 <= index < len(files):
        raise ValueError("Choose an original frame from this archive sequence.")
    record = files[index]
    return _frame(Path(root), record), record

