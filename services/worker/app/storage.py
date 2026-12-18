"""Bound caches and expire submitted FITS inputs; retain scientific results."""
from __future__ import annotations

import os
import json
import re
import shutil
import time
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Callable

GIB = 1024 ** 3
JOB_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
TERMINAL = {"succeeded", "failed", "cancelled"}
RECEIPT = re.compile(r"https://apps\.aavso\.org/exosite/[gd]/[1-9][0-9]*/?")


def mark_submitted(job: Path, receipt: str) -> bool:
    """Only the authenticated web service may attest a confirmed submission."""
    if not RECEIPT.fullmatch(receipt):
        raise ValueError("A confirmed AAVSO receipt is required")
    marker = job / "submitted-input-retention.json"
    if marker.is_symlink():
        raise ValueError("Invalid retention marker")
    if marker.exists():
        return False
    temporary = job / "submitted-input-retention.json.tmp"
    if temporary.is_symlink():
        raise ValueError("Invalid retention marker")
    temporary.write_text(json.dumps({"receipt_url": receipt, "requested_at": time.time()}))
    temporary.replace(marker)
    return True


def release_submitted_inputs(job: Path) -> int:
    """Expire FITS inputs only; keep outputs, settings, provenance and the job."""
    marker = job / "submitted-input-retention.json"
    if marker.is_symlink() or not marker.is_file():
        return 0
    record = json.loads(marker.read_text())
    if record.get("completed_at") or not RECEIPT.fullmatch(record.get("receipt_url", "")):
        return 0
    removed = 0
    # These directories contain inputs, never fitted outputs or submission files.
    for name in ("dataset", "science-input", "calibration-input", "preview-calibration"):
        root = job / name
        if root.is_symlink() or not root.is_dir():
            continue
        for parent, directories, files in os.walk(root, followlinks=False):
            directories[:] = [d for d in directories if not (Path(parent) / d).is_symlink()]
            for filename in files:
                file = Path(parent) / filename
                if not file.is_symlink() and re.search(r"\.(?:fits?|fts)(?:\.(?:gz|fz))?$", filename, re.I):
                    removed += file.stat().st_size
                    file.unlink()
    # Imported archives live in worker-owned storage. The web service owns
    # uploaded input.zip files and expires those separately after this request.
    for file in (job / "lco.zip", job / "microobservatory.zip"):
        if not file.parent.is_symlink() and not file.is_symlink() and file.is_file():
            removed += file.stat().st_size
            file.unlink()
    record.update(completed_at=time.time(), removed_bytes=removed)
    temporary = job / "submitted-input-retention.json.tmp"
    if temporary.is_symlink():
        raise ValueError("Invalid retention marker")
    temporary.write_text(json.dumps(record))
    temporary.replace(marker)
    return removed


class StorageFullError(OSError):
    pass


def require_space(path: Path, additional: int = 0) -> None:
    reserve = int(os.environ.get("EXOPLANET_WORLD_MIN_FREE_BYTES", os.environ.get("EXORELAY_MIN_FREE_BYTES", GIB)))
    if shutil.disk_usage(path).free < reserve + max(0, additional):
        raise StorageFullError("Storage is low. Try again when space is available.")


def touch_cache(job: Path) -> None:
    marker = job / ".cache-access"
    try:
        if marker.is_symlink():
            return
        if not marker.exists() or time.time() - marker.stat().st_mtime >= 60:
            marker.touch()
    except OSError:
        pass


def tree_size(path: Path) -> int:
    seen = set()
    total = 0
    for parent, directories, files in os.walk(path, followlinks=False):
        directories[:] = [name for name in directories if not (Path(parent) / name).is_symlink()]
        for name in files:
            file = Path(parent) / name
            try:
                stat = file.lstat()
                identity = (stat.st_dev, stat.st_ino)
                if not file.is_symlink() and identity not in seen:
                    seen.add(identity)
                    total += stat.st_size
            except FileNotFoundError:
                pass
    return total


def has_originals(job: Path) -> bool:
    dataset = job / "dataset"
    if dataset.is_symlink() or not dataset.is_dir():
        return False
    # Verify every immutable science frame in the saved review still exists.
    try:
        frames = json.loads((job / "observation-review.json").read_text())["frames"]
        if not isinstance(frames, list) or not frames:
            return False
        for frame in frames:
            relative = Path(frame["path"])
            file = dataset / relative
            if relative.is_absolute() or ".." in relative.parts or not file.is_file() or file.is_symlink() or dataset.resolve() not in file.resolve().parents:
                return False
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def remove_science_input(job: Path) -> int:
    staged = job / "science-input"
    if staged.is_symlink() or not staged.is_dir() or not has_originals(job):
        return 0
    size = tree_size(staged)
    shutil.rmtree(staged)
    return size


@contextmanager
def _caller_holds_locks():
    yield True


def _cache_access(job: Path, cache: Path) -> float:
    return max(cache.stat().st_mtime, (job / ".cache-access").stat().st_mtime if (job / ".cache-access").exists() else 0)


def cleanup_generated(work_root: Path, states, *, budget: int = 2 * GIB,
                      max_age: float = 7 * 86400, idle_age: float = 3600, now: float | None = None,
                      turn: Callable[[], AbstractContextManager[bool]] = _caller_holds_locks) -> dict:
    """Each observation is handled inside `turn()`, which excludes concurrent review/solver/reduction work and
    yields False while any is busy; the pass then stops and the next one starts over. By default the caller holds
    the locks for the whole pass. `states.get(job)` is read inside the turn, so it may look the state up live.

    Cache eviction preserves unknown jobs, symlinks and missing originals.
    Submitted FITS expiration additionally requires a durable receipt marker.
    Uploads are read-only in the worker service and are expired by the web
    service instead.
    """
    now = time.time() if now is None else now
    removed = {"science_input_bytes": 0, "preview_bytes": 0, "preview_jobs": 0, "submitted_input_bytes": 0}
    removed.update(result_bytes_saved=0, result_jobs_compacted=0)
    candidates = []
    total = 0
    for job in work_root.iterdir():
        if not JOB_ID.fullmatch(job.name) or job.is_symlink() or not job.is_dir():
            continue
        with turn() as free:
            if not free:
                return {**removed, "skipped": "busy"}
            total += _cleanup_job(job, states.get(job.name), now, idle_age, removed, candidates)
    for access, name, cache, size in sorted(candidates):
        if total <= budget and now - access < max_age:
            continue
        with turn() as free:
            if not free:
                return {**removed, "preview_bytes_remaining": total, "skipped": "busy"}
            # Checked again: the observation may have been opened or rerun since it was measured.
            if (cache.is_symlink() or not cache.is_dir() or states.get(name) not in TERMINAL | {"ready"}
                    or now - _cache_access(cache.parent, cache) < idle_age):
                continue
            shutil.rmtree(cache)
        total -= size
        removed["preview_bytes"] += size
        removed["preview_jobs"] += 1
    return {**removed, "preview_bytes_remaining": total}


def _cleanup_job(job: Path, state, now: float, idle_age: float, removed: dict, candidates: list) -> int:
    """One observation's share of cleanup_generated; returns the size of its preview cache."""
    size = 0
    if state == "succeeded":
        removed["submitted_input_bytes"] += release_submitted_inputs(job)
        marker = job / "submitted-input-retention.json"
        if marker.is_file() and not marker.is_symlink() and RECEIPT.fullmatch(json.loads(marker.read_text()).get("receipt_url", "")):
            from .result_storage import compact_results
            record = job / "results-storage.json"
            saved = json.loads(record.read_text()) if record.is_file() and not record.is_symlink() else {}
            # A package/refit can materialize files for submission. Leave them
            # available for an hour; submission itself times out at 20 minutes.
            if now - saved.get("restored_at", 0) >= 3600:
                result = compact_results(job)
                if result:
                    removed["result_bytes_saved"] += result["original_allocated_bytes"] - result["archive_allocated_bytes"] - result["metadata_allocated_bytes"]
                    removed["result_jobs_compacted"] += 1
    cache = job / "preview-calibration"
    if cache.is_dir() and not cache.is_symlink():
        size = tree_size(cache)
        access = _cache_access(job, cache)
        if state in TERMINAL | {"ready"} and now - access >= idle_age and has_originals(job):
            candidates.append((access, job.name, cache, size))
    if state == "succeeded":
        removed["science_input_bytes"] += remove_science_input(job)
    return size
