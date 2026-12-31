"""read only archive input delivery during import"""
import asyncio
from contextlib import ExitStack, contextmanager
import errno
import json
from functools import lru_cache
import os
from pathlib import Path
import re
import stat
import time
from uuid import uuid4

from .archive_providers import PROVIDERS, filename_pattern, frame_path, role_folders
from .browser_lco_inputs import frame_index, metadata_version
from .lco_downloads import checksum_name

PROGRESS = ".browser-import-zip.json"
SHA = re.compile(r"[a-f0-9]{64}")
DIRECTORY_FDS = (os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
                 and os.stat in os.supports_follow_symlinks and hasattr(os, "O_DIRECTORY")
                 and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_NONBLOCK"))


def zip_progress(root, token, size, *, complete=False):
    temporary = root / (PROGRESS + ".part")
    temporary.write_text(json.dumps({"token": token, "bytes": size, "complete": complete}))
    temporary.replace(root / PROGRESS)


def start_zip(root):
    token = str(uuid4())
    zip_progress(root, token, 0)
    return token


@lru_cache(maxsize=4)
def _selection(path, version):
    value = json.loads(path.read_text())
    if (metadata_version(path) != version or not SHA.fullmatch(value.get("id", ""))
            or not isinstance(value.get("files"), list) or not 0 < len(value["files"]) <= 10_000):
        raise ValueError("This observation has no valid saved archive selection.")
    return value


class SelectionPending(ValueError):
    pass


def manifest(root):
    if root.is_symlink():
        raise ValueError("Invalid observation input path.")
    for provider in (*PROVIDERS, "microobservatory"):
        path = root / f"{provider}-source.json"
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= 16 * 1024**2:
            return provider, _selection(path, metadata_version(path))
    raise SelectionPending("This observation has no saved archive selection.")


def _regular(path, parent):
    return (not parent.is_symlink() and not path.parent.is_symlink() and not path.is_symlink()
            and path.is_file() and path.resolve().is_relative_to(parent.resolve()))


@contextmanager
def _staged_lookup(root, provider, selection):
    """Hold validated directory handles for one poll."""
    if not DIRECTORY_FDS:
        yield None
        return
    with ExitStack() as stack:
        directories = []

        def directory(name, parent=None):
            descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, descriptor)
            directories.append((name, parent, descriptor))
            return descriptor

        try:
            job = directory(root)
            checksums = directory(f".{provider}-checksums-{selection}", job)
            staging = directory(f".{provider}-downloading-{selection}", job)
        except OSError as error:
            if error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                raise
            yield lambda _: None
            return
        folders = {}
        for folder in role_folders(provider):
            try:
                folders[folder] = directory(folder, staging)
            except OSError as error:
                if error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                    raise

        def lookup(relative):
            folder, name = relative.split("/")
            if folder not in folders:
                return None
            image = os.stat(name, dir_fd=folders[folder], follow_symlinks=False)
            if not stat.S_ISREG(image.st_mode):
                return None
            sidecar = checksum_name(relative) + ".sha256"
            info = os.stat(sidecar, dir_fd=checksums, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_size != 64:
                return None
            fd = os.open(sidecar, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=checksums)
            try:
                if not os.path.samestat(info, os.fstat(fd)):
                    return None
                return image.st_size, os.read(fd, 65).decode("ascii", errors="replace")
            finally:
                os.close(fd)

        yield lookup
        #discard detached directories after publication
        for name, parent, descriptor in directories:
            if not os.path.samestat(os.stat(name, dir_fd=parent, follow_symlinks=False), os.fstat(descriptor)):
                raise FileNotFoundError


def _record(root, provider, selected, index, selection, lookup=None):
    name = selected["filename"]
    if not isinstance(name, str) or not filename_pattern(provider).fullmatch(name):
        raise ValueError("Invalid archive original filename.")
    relative = frame_path(provider, selected)
    staging = root / f".{provider}-downloading-{selection}"
    original = staging / relative
    if lookup:
        saved = lookup(relative)
        if not saved:
            return None
        size, digest = saved
    else:
        checksum = root / f".{provider}-checksums-{selection}" / (checksum_name(relative) + ".sha256")
        if not _regular(checksum, root) or checksum.stat().st_size != 64 or not _regular(original, staging):
            return None
        with checksum.open("rb") as source:
            digest = source.read(65).decode("ascii", errors="replace")
        size = original.stat().st_size
    if not SHA.fullmatch(digest) or size <= 0:
        return None
    role = {"role": selected.get("role", "science")} if len(PROVIDERS[provider]["roles"]) > 1 else {}
    return original, {"index": index, "path": relative, "bytes": size, "sha256": digest, **role}


def status(root, state):
    provider, selected = manifest(root)
    result = {"version": 1, "provider": provider, "selection": selected["id"], "state": state,
              "total": len(selected["files"]), "files": [], "complete": False}
    if provider == "microobservatory":
        progress = root / PROGRESS
        if _regular(progress, root) and progress.stat().st_size < 1024:
            saved = json.loads(progress.read_text())
            completed = saved.get("complete") is True
            archive = root / ("microobservatory.zip" if completed else ".microobservatory-downloading")
            if _regular(archive, root) and (completed or state != "queued"):
                result["zip"] = saved
                result["complete"] = completed
        return result
    if (root / "dataset" / f"{provider}-provenance.json").is_file():
        _, files, selection_id = frame_index(root, provider)
        if selection_id != selected["id"]:
            raise ValueError("The archive sequence changed during transfer.")
        result.update(files=files, complete=True)
    else:
        try:
            with _staged_lookup(root, provider, selected["id"]) as lookup:
                for index, frame in enumerate(selected["files"]):
                    try:
                        record = _record(root, provider, frame, index, selected["id"], lookup)
                    except FileNotFoundError:
                        continue  #frame is not staged yet
                    if record:
                        result["files"].append(record[1])
        except FileNotFoundError:
            result["files"].clear()
    return result


def original(root, index, selection):
    provider, selected = manifest(root)
    if provider == "microobservatory" or selection != selected["id"] or type(index) is not int or not 0 <= index < len(selected["files"]):
        raise ValueError("The archive sequence changed during transfer.")
    #retry at published location after rename
    try:
        record = _record(root, provider, selected["files"][index], index, selected["id"])
    except FileNotFoundError:
        record = None
    if record:
        return record
    if (root / "dataset" / f"{provider}-provenance.json").is_file():
        _, files, selection_id = frame_index(root, provider)
        if selection_id != selection or index >= len(files):
            raise ValueError("The archive sequence changed during transfer.")
        frame = files[index]
        path = root / "dataset" / frame["path"]
        if _regular(path, root / "dataset") and path.stat().st_size == frame["bytes"]:
            return path, frame
    raise ValueError("This original frame is not ready to transfer.")


async def zip_chunks(root, token, request, get_state):
    """read committed zip prefixes only"""
    source, offset = None, 0
    deadline = time.monotonic() + 1250
    try:
        while time.monotonic() < deadline:
            if await request.is_disconnected():
                return
            state = await asyncio.to_thread(get_state)
            if state in {"failed", "cancelled", "deleting"}:
                raise ValueError("The archive import stopped before its ZIP was complete.")
            progress = json.loads((root / PROGRESS).read_text())
            if progress.get("token") != token or type(progress.get("bytes")) is not int or progress["bytes"] < offset:
                raise ValueError("This archive download was restarted.")
            if source is None:
                path = root / "microobservatory.zip" if progress.get("complete") else root / ".microobservatory-downloading"
                if _regular(path, root):
                    try:
                        source = path.open("rb")
                    except FileNotFoundError:
                        pass  #zip publication can rename path
            if source is not None:
                while offset < progress["bytes"]:
                    chunk = source.read(min(256 * 1024, progress["bytes"] - offset))
                    if not chunk:
                        raise ValueError("The saved archive stream was truncated.")
                    offset += len(chunk)
                    yield chunk
                if progress.get("complete"):
                    return
            await asyncio.sleep(.2)
        raise ValueError("The archive download timed out.")
    finally:
        if source is not None:
            source.close()
