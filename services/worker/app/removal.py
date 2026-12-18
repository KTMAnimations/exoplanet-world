"""Removing a deleted observation's files without making the request wait for them.

A night of frames is gigabytes in hundreds of files, and unlinking them takes seconds. The delete request used to do
that while holding the lock every other job action needs, so one deletion held up the next and whatever else was
asked for meanwhile. Instead the folder is renamed into a holding folder on the same disk, which is immediate and
makes it unreachable under the observation's id, and one background thread removes what is held.

The holding folder is not an observation id, so storage retention, input expiry and the listings never look in it.
A restart can leave folders there; ``sweep`` removes them at startup.
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path
from queue import SimpleQueue
from threading import Lock, Thread
from uuid import uuid4

HOLDING = ".deleting"

_pending: SimpleQueue[Path] = SimpleQueue()
_start = Lock()
_thread: Thread | None = None


def _remove(path: Path) -> None:
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass
    except OSError:
        # Left in the holding folder; the next startup tries again.
        logging.getLogger(__name__).exception("Could not remove %s", path.name)


def _work() -> None:
    while True:
        _remove(_pending.get())


def _later(path: Path) -> None:
    global _thread
    _pending.put(path)
    with _start:
        if _thread is None or not _thread.is_alive():
            _thread = Thread(target=_work, name="observation-removal", daemon=True)
            _thread.start()


def remove(job_path: Path) -> None:
    """Takes the observation's folder out of its place at once and removes its files in the background.

    The caller has already checked that nothing is running in it and that the path is the observation's own."""
    if job_path.is_symlink() or not job_path.is_dir():
        job_path.unlink(missing_ok=True)
        return
    try:
        holding = job_path.parent / HOLDING
        holding.mkdir(exist_ok=True)
        held = holding / f"{job_path.name}-{uuid4().hex}"
        job_path.rename(held)
    except OSError:
        # No rename on this disk: remove in place, as before.
        shutil.rmtree(job_path)
        return
    _later(held)


def sweep(work_root: Path) -> int:
    """Queues whatever an earlier run left in the holding folder. Returns how many folders were found."""
    holding = work_root / HOLDING
    if holding.is_symlink() or not holding.is_dir():
        return 0
    found = [path for path in holding.iterdir() if not path.is_symlink()]
    for path in found:
        _later(path)
    return len(found)
