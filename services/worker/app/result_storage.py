"""Losslessly compact submitted results; callers exclude active worker operations."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import time
from types import SimpleNamespace
import zipfile

ARCHIVE = "results.zip"
MAX_FILES = 10000
MAX_BYTES = 1024 ** 3
MAX_FILE_BYTES = 256 * 1024 ** 2


def members(bundle):
    entries = bundle.infolist()
    names = set()
    if len(entries) > MAX_FILES or sum(item.file_size for item in entries) > MAX_BYTES or any(item.file_size > MAX_FILE_BYTES for item in entries):
        raise ValueError("Results archive exceeds its storage limits.")
    for item in entries:
        name = item.filename
        parts = name.split("/")
        if (len(parts) < 2 or parts[0] != "output" or any(p in {"", ".", ".."} for p in parts)
                or "\\" in name or "\0" in name or name in names or item.is_dir()
                or item.flag_bits & 1 or item.compress_type not in {0, 8}
                or (item.external_attr >> 16) & 0o170000 == 0o120000):
            raise ValueError("Invalid results archive entry.")
        names.add(name)
    return entries


def archive_path(root):
    path = root / ARCHIVE
    if root.is_symlink() or path.is_symlink():
        raise ValueError("Invalid results storage path.")
    return path


class ArchivedResult:
    """Read-only file interface for the worker's saved scientific measurements."""
    def __init__(self, root, info):
        self.root, self.info = root, info
        self.name = PurePosixPath(info.filename).name

    def relative_to(self, output):
        return (self.root / self.info.filename).relative_to(output)

    def __eq__(self, other):
        return isinstance(other, ArchivedResult) and self.root == other.root and self.info.filename == other.info.filename

    def stat(self):
        return SimpleNamespace(st_size=self.info.file_size)

    def is_file(self):
        return True

    def read_bytes(self):
        try:
            with zipfile.ZipFile(archive_path(self.root)) as bundle:
                return bundle.read(self.info.filename)  # zipfile verifies each member's CRC.
        except FileNotFoundError:
            # Restoration publishes every original before unlinking its archive.
            return (self.root / self.info.filename).read_bytes()

    def read_text(self, encoding="utf-8"):
        return self.read_bytes().decode(encoding)


def archived_outputs(output, pattern):
    path = archive_path(output.parent)
    if output.name != "output" or not path.is_file():
        return []
    try:
        with zipfile.ZipFile(path) as bundle:
            return [ArchivedResult(output.parent, item) for item in members(bundle)
                    if PurePosixPath(item.filename).match(pattern)]
    except FileNotFoundError:
        return []  # A concurrent restoration finished; use the complete loose tree.


def restore_results(root):
    """Materialize results only for a write/refit/package operation, never a view."""
    archive = archive_path(root)
    if not archive.is_file():
        return
    output = root / "output"
    if output.is_symlink():
        raise ValueError("Invalid output directory.")
    # A previous compaction may have stopped partway through removing loose copies.
    # Verify those copies before completing the restoration, never overwrite edits.
    with zipfile.ZipFile(archive) as bundle:
        entries = members(bundle)
        for item in entries:
            path = root / item.filename
            if path.is_symlink() or any(p.is_symlink() for p in path.parents if p.is_relative_to(root)):
                raise ValueError("Invalid output path.")
            if path.exists() and (not path.is_file() or path.read_bytes() != bundle.read(item)):
                raise ValueError("Loose results differ from their saved archive.")
        for item in entries:
            path = root / item.filename
            if path.exists():
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".restore-", delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    with bundle.open(item) as source:
                        shutil.copyfileobj(source, stream)
                    os.chmod(temporary, 0o640)
                    stream.flush()
                    os.fsync(stream.fileno())
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
    from .input_retention import write
    record = root / "results-storage.json"
    saved = json.loads(record.read_text()) if record.is_file() and not record.is_symlink() else {}
    write(record, {**saved, "restored_at": time.time()})
    archive.unlink()  # All entries have passed CRC validation and are durable.
    from .storage import touch_cache
    touch_cache(root)  # Keep files available through a submission (20-minute timeout).


def compact_results(root):
    """Publish a verified archive atomically before removing any identical loose bytes."""
    archive = archive_path(root)
    output = root / "output"
    if output.is_symlink() or not output.is_dir():
        return None
    if archive.exists():
        restore_results(root)  # Resume safely after an interrupted compaction.
    paths = sorted(output.rglob("*"))
    if any(p.is_symlink() or not (p.is_file() or p.is_dir()) for p in paths):
        raise ValueError("Results contain an unsupported file.")
    paths = [p for p in paths if p.is_file()]
    sizes = [p.stat().st_size for p in paths]
    total = sum(sizes)
    if not paths or len(paths) > MAX_FILES or total > MAX_BYTES or any(size > MAX_FILE_BYTES for size in sizes):
        return None
    allocated = sum(p.stat().st_blocks * 512 for p in paths)
    from .storage import require_space
    require_space(root, total)
    hashes = {}
    with tempfile.NamedTemporaryFile(dir=root, prefix=".results-", suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9, allowZip64=False) as bundle:
            for path in paths:
                name = path.relative_to(root).as_posix()
                hashes[name] = hashlib.sha256(path.read_bytes()).digest()
                bundle.write(path, name, compress_type=zipfile.ZIP_STORED if path.suffix.lower() in {".png", ".jpg", ".jpeg"} else zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(temporary) as bundle:
            entries = members(bundle)
            if {item.filename for item in entries} != set(hashes):
                raise ValueError("Results archive is incomplete.")
            for item in entries:
                if hashlib.sha256(bundle.read(item)).digest() != hashes[item.filename]:
                    raise ValueError("Results archive failed byte verification.")
        if any(hashlib.sha256(p.read_bytes()).digest() != hashes[p.relative_to(root).as_posix()] for p in paths):
            raise ValueError("Results changed during compaction.")
        # Do not replace loose files with an archive that consumes more space.
        if temporary.stat().st_blocks * 512 + 4096 >= allocated:
            return None
        os.chmod(temporary, 0o640)
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        temporary.replace(archive)
        directory = os.open(root, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        record = {"version": 1, "files": len(paths), "original_bytes": total, "original_allocated_bytes": allocated,
                  "archive_bytes": archive.stat().st_size, "archive_allocated_bytes": archive.stat().st_blocks * 512}
        from .input_retention import write
        write(root / "results-storage.json", record)
        record["metadata_allocated_bytes"] = (root / "results-storage.json").stat().st_blocks * 512
        for path in paths:
            path.unlink()
        for path in sorted((p for p in output.rglob("*") if p.is_dir()), reverse=True):
            path.rmdir()
        output.rmdir()
        return record
    finally:
        temporary.unlink(missing_ok=True)
