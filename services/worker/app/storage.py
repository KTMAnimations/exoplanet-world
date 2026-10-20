"""Bound regenerable working files; original observations and results are never pruned."""
from __future__ import annotations

import os
import json
import re
import shutil
import time
from pathlib import Path

GIB = 1024 ** 3
JOB_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
TERMINAL = {"succeeded", "failed", "cancelled"}


class StorageFullError(OSError):
    pass


def require_space(path: Path, additional: int = 0) -> None:
    reserve = int(os.environ.get("EXORELAY_MIN_FREE_BYTES", GIB))
    if shutil.disk_usage(path).free < reserve + max(0, additional):
        raise StorageFullError("Storage is low. New processing is paused until space is available. Your original data and saved results have not been removed.")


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


def cleanup_generated(work_root: Path, states: dict[str, str], *, budget: int = 2 * GIB,
                      max_age: float = 7 * 86400, idle_age: float = 3600, now: float | None = None) -> dict:
    """Caller must exclude concurrent review/solver/reduction work with its locks.

    Only these two allowlisted derived directories can be removed. Unknown jobs,
    symlinked directories and observations without local originals are preserved.
    """
    now = time.time() if now is None else now
    removed = {"science_input_bytes": 0, "preview_bytes": 0, "preview_jobs": 0}
    candidates = []
    total = 0
    for job in work_root.iterdir():
        if not JOB_ID.fullmatch(job.name) or job.is_symlink() or not job.is_dir():
            continue
        state = states.get(job.name)
        cache = job / "preview-calibration"
        if cache.is_dir() and not cache.is_symlink():
            size = tree_size(cache)
            total += size
            access = max(cache.stat().st_mtime, (job / ".cache-access").stat().st_mtime if (job / ".cache-access").exists() else 0)
            if state in TERMINAL | {"ready"} and now - access >= idle_age and has_originals(job):
                candidates.append((access, job.name, cache, size))
        if state == "succeeded":
            removed["science_input_bytes"] += remove_science_input(job)
    for access, _name, cache, size in sorted(candidates):
        if total <= budget and now - access < max_age:
            continue
        shutil.rmtree(cache)
        total -= size
        removed["preview_bytes"] += size
        removed["preview_jobs"] += 1
    return {**removed, "preview_bytes_remaining": total}
