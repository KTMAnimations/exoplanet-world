"""remove deleted files without blocking request"""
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
        #left in holding folder for next startup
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
    """move folder aside then remove in background"""
    if job_path.is_symlink() or not job_path.is_dir():
        job_path.unlink(missing_ok=True)
        return
    try:
        holding = job_path.parent / HOLDING
        holding.mkdir(exist_ok=True)
        held = holding / f"{job_path.name}-{uuid4().hex}"
        job_path.rename(held)
    except OSError:
        #no rename so remove in place
        shutil.rmtree(job_path)
        return
    _later(held)


def sweep(work_root: Path) -> int:
    """queue leftovers from earlier run"""
    holding = work_root / HOLDING
    if holding.is_symlink() or not holding.is_dir():
        return 0
    found = [path for path in holding.iterdir() if not path.is_symlink()]
    for path in found:
        _later(path)
    return len(found)
