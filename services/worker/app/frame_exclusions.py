"""Persist review choices separately from the original observation and FITS files."""
import json
from pathlib import Path
from uuid import uuid4


def normalize_exclusions(review: dict, paths: list[str]) -> list[str]:
    known = [frame["path"] for frame in review["frames"]]
    if not isinstance(paths, list) or any(not isinstance(path, str) or path not in known for path in paths):
        raise ValueError("Excluded frames must belong to this observation.")
    selected = set(paths)
    if not any(path not in selected for path in known):
        raise ValueError("Keep at least one science frame.")
    return [path for path in known if path in selected]


def load_exclusions(root: Path, review: dict, revision: str) -> list[str]:
    try:
        saved = json.loads((root / "frame-exclusions.json").read_text(encoding="utf-8"))
        if saved["revision"] == revision:
            return normalize_exclusions(review, saved["excluded_frames"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return []


def save_exclusions(root: Path, review: dict, revision: str, paths: list[str]) -> list[str]:
    paths = normalize_exclusions(review, paths)
    temporary = root / f".frame-exclusions-{uuid4().hex}.tmp"
    try:
        temporary.write_text(json.dumps({"revision": revision, "excluded_frames": paths}), encoding="utf-8")
        temporary.replace(root / "frame-exclusions.json")
    finally:
        temporary.unlink(missing_ok=True)
    return paths
