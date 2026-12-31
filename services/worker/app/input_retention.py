"""expire idle source bytes, keep observations"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import time
from uuid import uuid4

from .archive_providers import MANIFESTS as ARCHIVE_MANIFESTS, PROVENANCE as ARCHIVE_PROVENANCE, PROVIDERS, staging_directory
from .storage import JOB_ID, tree_size

#frames wait six hours before reduction
IDLE_SECONDS = 6 * 3600
#finished reduction frames go after an hour
FINISHED_IDLE_SECONDS = 3600
#refit source is small report
REPORT_IDLE_SECONDS = 86400
MARKER = "input-retention.json"
MANIFESTS = (*ARCHIVE_MANIFESTS, "microobservatory-source.json")
DIRECTORIES = ("dataset", "science-input", "calibration-input", "preview-calibration")


def write(path, value):
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(value, allow_nan=False))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def record(root):
    path = root / MARKER
    if path.is_symlink():
        raise ValueError("Invalid input retention record.")
    return json.loads(path.read_text()) if path.is_file() else {}


def last_used(root, saved=None):
    saved = record(root) if saved is None else saved
    if saved.get("last_used_at") is not None:
        return float(saved["last_used_at"])
    candidates = [root / name for name in (".cache-access", "observation-review.json", "report-review.json",
                  "reduction-selection.json", *MANIFESTS)]
    stamps = [path.stat().st_mtime for path in candidates if path.is_file() and not path.is_symlink()]
    return max(stamps, default=root.stat().st_mtime)


def idle_seconds(state, root=None):
    """source byte lifetime by worker state"""
    if root is not None and (root / "refit-input.txt").is_file():
        return REPORT_IDLE_SECONDS
    return FINISHED_IDLE_SECONDS if getattr(state, "value", state) == "succeeded" else IDLE_SECONDS


def sources(root):
    """source bytes expiry removes"""
    staging = [path for provider in PROVIDERS for stage in ("downloading", "checksums") for path in root.glob(f".{provider}-{stage}-*")]
    for directory in [*(root / name for name in DIRECTORIES), *staging]:
        if directory.is_symlink() or not directory.is_dir():
            continue
        if directory.name.startswith(".") and not staging_directory(directory.name):
            continue
        yield directory
    for name in ("lco.zip", "microobservatory.zip", ".microobservatory-downloading", "refit-input.txt"):
        path = root / name
        if path.is_file() and not path.is_symlink():
            yield path


def held_bytes(root):
    """source bytes held on server now"""
    if root.is_symlink() or not root.is_dir() or not JOB_ID.fullmatch(root.name):
        return 0
    return sum(tree_size(path) if path.is_dir() else path.stat().st_size for path in sources(root))


def status(root, idle=IDLE_SECONDS):
    if not root.is_dir() or root.is_symlink():
        return {"expired": False, "restore": "upload", "expires_at": None}
    saved = record(root)
    used = last_used(root, saved)
    return {"expired": bool(saved.get("expired_at")), "expired_at": saved.get("expired_at"),
            "last_used_at": used, "expires_at": used + idle,
            "restore": "archive" if any((root / name).is_file() for name in MANIFESTS) else "upload"}


def touch(root, *, now=None, idle=IDLE_SECONDS):
    if root.is_symlink():
        raise ValueError("Invalid observation directory.")
    root.mkdir(parents=True, exist_ok=True)
    saved = record(root)
    if saved.get("expired_at"):
        return status(root, idle)
    now = time.time() if now is None else now
    if now - float(saved.get("last_used_at", 0)) >= 60:
        write(root / MARKER, {"version": 1, "last_used_at": now})
    return status(root, idle)


def verify_archive(root):
    manifests = [root / name for name in MANIFESTS if (root / name).is_file()]
    if (root.is_symlink() or len(manifests) != 1 or manifests[0].is_symlink()
            or (root / "refit-input.txt").exists() or (root / "observation-review.json").is_symlink()):
        raise ValueError("Missing archive source.")
    path = manifests[0]
    manifest = json.loads(path.read_text())
    files = manifest["files"]
    if not isinstance(files, list) or not files or not all(isinstance(item, dict) and item for item in files):
        raise ValueError("Missing archive files.")
    if path.name == "microobservatory-source.json":
        from .microobservatory import FILE_ROOT
        if (any(not item["url"].startswith(FILE_ROOT) or not item["observed_at"] for item in files)
                or hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest() != manifest["id"]):
            raise ValueError("Invalid MicroObservatory files.")
    elif path.name == "lco-source.json":
        if (not manifest["query"]["target"] or not isinstance(manifest["query"]["start"], str)
                or hashlib.sha256(json.dumps([item["id"] for item in files]).encode()).hexdigest() != manifest["id"]):
            raise ValueError("Invalid LCO files.")
    elif path.name == "liverpool-source.json":
        from .liverpool import download_links
        download_links(files, manifest["id"])
    elif path.name == "eso-source.json":
        from .eso import download_plan
        download_plan(manifest)
    elif path.name == "noirlab-source.json":
        from .noirlab import check_manifest
        check_manifest(manifest)
    else:
        raise ValueError("Unknown archive.")


def expire(root, *, now=None, idle=IDLE_SECONDS):
    """caller holds worker locks, no active work"""
    if root.is_symlink() or not root.is_dir() or not JOB_ID.fullmatch(root.name):
        return 0
    now = time.time() if now is None else now
    saved = record(root)
    used = last_used(root, saved)
    if now - used < idle:
        return 0
    #save wcs and exclusions before deleting pixels
    workspace = root / "input-restore-workspace.json"
    if not saved.get("expired_at") and (root / "observation-review.json").is_file():
        write(root / "input-restore-review.json", json.loads((root / "observation-review.json").read_text()))
        from .execution_workspace import export_workspace
        try:
            write(workspace, export_workspace(root))
        except (OSError, ValueError, KeyError, TypeError):
            pass  #failed inspection can be restored from source
    setup = root / "observing-setup.json"
    if not saved.get("expired_at") and setup.is_file():
        selection = root / "reduction-selection.json"
        staged = json.loads(selection.read_text()).get("staged_frames") if selection.is_file() else None
        if staged and (json.loads(setup.read_text()).get("instrument") == "lco" or (root / "lco-source.json").is_file()):
            from .observing_setup import refresh_lco_setup
            refresh_lco_setup(root)  #keep verified hardware for submission
        write(root / "input-restore-setup.json", json.loads(setup.read_text()))
    provenance = root / "input-provenance.json"
    for name in (*ARCHIVE_PROVENANCE, "microobservatory-provenance.json"):
        original = root / "dataset" / name
        if not saved.get("expired_at") and original.is_file() and not original.is_symlink():
            write(provenance, json.loads(original.read_text()))
    saved.update(version=1, last_used_at=used, expired_at=saved.get("expired_at", now))
    write(root / MARKER, saved)  #recovery visible after interrupted deletion
    removed = 0
    for path in list(sources(root)):
        if path.is_dir():
            removed += tree_size(path)
            shutil.rmtree(path)
        else:
            removed += path.stat().st_size
            path.unlink()
    saved["removed_bytes"] = saved.get("removed_bytes", 0) + removed
    write(root / MARKER, saved)
    return removed


def finish_restore(root, old_review=None):
    from .execution_workspace import frame_map, import_workspace
    if old_review is not None:
        current = json.loads((root / "observation-review.json").read_text())
        frame_map(old_review["frames"], current["frames"])
        provenance = root / "input-provenance.json"
        if provenance.is_file():
            from .file_integrity_receipts import VerifiedInputs, identity
            #reuse checks from this import
            receipts = VerifiedInputs(root)
            dataset = (root / "dataset").resolve()
            for frame in json.loads(provenance.read_text()).get("files", []):
                if frame.get("sha256"):
                    path = dataset / frame["path"]
                    if not path.resolve().is_relative_to(dataset):
                        raise ValueError("Invalid saved archive frame.")
                    with path.open("rb") as stream:
                        checked = identity(os.fstat(stream.fileno()))
                        if receipts.digest(stream) != frame["sha256"] or identity(path.stat()) != checked:
                            raise ValueError("The archive's pixels changed. Import it as a new observation before reusing star selections.")
            receipts.flush()
        write(root / "observation-review.json", old_review)
        workspace = root / "input-restore-workspace.json"
        if workspace.is_file():
            import_workspace(root, json.loads(workspace.read_text()))
    setup = root / "input-restore-setup.json"
    if setup.is_file():
        write(root / "observing-setup.json", json.loads(setup.read_text()))
    write(root / MARKER, {"version": 1, "last_used_at": time.time()})
