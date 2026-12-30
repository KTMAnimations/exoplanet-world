"""admission estimates for sequences and downloads"""
from __future__ import annotations

import math
import os
from pathlib import Path
import shutil
import sys

GIB = 1024**3


def available_memory() -> int | None:
    """use host memory and cgroup limits"""
    limits = []
    try:
        values = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        limits.append(int(values["MemAvailable"].split()[0]) * 1024)
    except (OSError, KeyError, ValueError):
        try:
            pages, page_size = os.sysconf("SC_AVPHYS_PAGES"), os.sysconf("SC_PAGE_SIZE")
            if pages > 0 and page_size > 0:
                limits.append(pages * page_size)
        except (OSError, ValueError, AttributeError):
            pass
    if not limits and sys.platform == "win32":
        import ctypes
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                        *[(name, ctypes.c_ulonglong) for name in
                          ("total", "available", "total_page", "available_page", "total_virtual", "available_virtual", "extended")]]
        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            limits.append(status.available)
    if not limits and sys.platform == "darwin":
        import subprocess
        import re
        try:
            output = subprocess.check_output(["/usr/bin/vm_stat"], text=True, timeout=5)
            page_size = int(re.search(r"page size of (\d+) bytes", output)[1])
            pages = sum(int(re.search(rf"Pages {kind}:\s+(\d+)", output)[1])
                        for kind in ("free", "inactive", "speculative"))
            limits.append(page_size * pages)
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            pass
    try:
        group = next(line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0::"))
        mount = Path("/sys/fs/cgroup")
        current = mount / group.lstrip("/")
        for directory in [current, *current.parents]:
            if not directory.is_relative_to(mount):
                break
            try:
                maximum = (directory / "memory.max").read_text().strip()
                if maximum != "max":
                    used = int((directory / "memory.current").read_text())
                    limits.append(max(0, int(maximum) - used))
            except (OSError, ValueError):
                continue
    except (OSError, StopIteration):
        pass
    return min(limits) if limits else None


def memory_required(frames: int, width: int, height: int) -> int:
    #estimate only and never refuse reductions
    return 256 * 1024**2 + width * height * 96 + frames * (11 * 20 * 20 * 3 * 8 + 32768)


def download_limit() -> int:
    available = available_memory()
    #leave room for validation and worker
    return min(256 * 1024**2, available // 4) if available is not None else 256 * 1024**2


def download_workers() -> int:
    #four buffers per slot for downloads
    available = available_memory()
    return max(1, min(4, available // GIB)) if available is not None else 1


def overlap_downloads(workers: int) -> bool:
    #extra buffer only with enough memory
    available = available_memory()
    return 1 < workers <= 4 and available is not None and available >= (workers + 1) * GIB


def import_bytes(frames, width, height, downloaded, total_bytes):
    #estimate bytes from actual and average sizes
    estimated_bytes = total_bytes + math.ceil(total_bytes / downloaded * 1.2) * (frames - downloaded)
    working_bytes = 512 * 1024**2 + width * height * 16 + frames * 65536
    return estimated_bytes, working_bytes


def initial_import_bytes(manifest, first=None):
    files = manifest.get("files") or []
    if not files:
        return 0
    if first is not None:
        length, width, height = first
        return sum(import_bytes(len(files), width, height, 1, length))
    #use published sizes where available
    known = sum(frame["bytes_expected"] for frame in files if isinstance(frame, dict)
                and type(frame.get("bytes_expected")) is int and frame["bytes_expected"] > 0)
    return sum(import_bytes(len(files), 0, 0, len(files), known))


def check_import_space(root: Path, frames: int, width: int, height: int, *,
                       downloaded: int, total_bytes: int, written_bytes: int) -> dict:
    estimated_bytes, working_bytes = import_bytes(frames, width, height, downloaded, total_bytes)
    additional = estimated_bytes - written_bytes + working_bytes
    reserve = int(os.environ.get("EXOPLANET_WORLD_MIN_FREE_BYTES", GIB))
    free = shutil.disk_usage(root).free
    if additional + reserve > free:
        raise ValueError(f"This complete sequence needs about {(additional + reserve) / GIB:.1f} GB free "
                         f"for import, review and reduction; {free / GIB:.1f} GB is available.")
    return {"frames": frames, "width": width, "height": height, "download_bytes": total_bytes,
            "estimated_download_bytes": estimated_bytes, "derived_bytes": working_bytes,
            "reserve_bytes": reserve, "additional_disk_bytes": additional}
