"""Admission estimates for complete LCO sequences and bounded downloads."""
from __future__ import annotations

import math
import os
from pathlib import Path
import shutil
import sys

GIB = 1024**3


def available_memory() -> int | None:
    """Use current host availability and any enclosing cgroup memory limits."""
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
    # One image's calibration/registration working arrays, plus EXOTIC's
    # target + ten comparisons, aperture/annulus grids and fit scratch arrays.
    return 256 * 1024**2 + width * height * 96 + frames * (11 * 20 * 20 * 3 * 8 + 32768)


def check_memory(frames: int, width: int, height: int) -> int:
    # Estimate only — never refuse a reduction up front. memory_required is a
    # conservative guess about peak usage, so comparing it to a momentary
    # MemAvailable reading would stop work that usually fits. If a sequence
    # genuinely exhausts memory it fails during the attempt, and the user can
    # retry once the host is quieter; we do not pre-empt that here.
    return memory_required(frames, width, height)


def download_limit() -> int:
    available = available_memory()
    # Joining response chunks can briefly hold two copies of one compressed
    # file. Leave room for validation and the rest of the worker.
    return min(256 * 1024**2, available // 4) if available is not None else 256 * 1024**2


def download_workers() -> int:
    # Four worst-case 256 MiB buffers per slot cover response joining, the
    # retained result and validation scratch, with most memory still available
    # for other work on ordinary (roughly 10 MiB) compressed images.
    available = available_memory()
    return max(1, min(4, available // GIB)) if available is not None else 1


def overlap_downloads(workers: int) -> bool:
    # One extra completed original lets the caller validate/write it while all
    # network slots stay occupied. Reserve the same conservative GiB for that
    # buffer; smaller or unknown memory budgets keep the original pipeline.
    available = available_memory()
    return 1 < workers <= 4 and available is not None and available >= (workers + 1) * GIB


def check_import_space(root: Path, frames: int, width: int, height: int, *,
                       downloaded: int, total_bytes: int, written_bytes: int) -> dict:
    # Actual bytes for received files; a 20% allowance on the measured average
    # for remaining files. Refine the estimate on every download, not just the
    # first. Native originals are stored once. Review masks are applied in
    # memory; EXOTIC uses small placeholders and reads one original at a time.
    estimated_bytes = total_bytes + math.ceil(total_bytes / downloaded * 1.2) * (frames - downloaded)
    working_bytes = 512 * 1024**2 + width * height * 16 + frames * 65536
    additional = estimated_bytes - written_bytes + working_bytes
    reserve = int(os.environ.get("EXOPLANET_WORLD_MIN_FREE_BYTES", os.environ.get("EXORELAY_MIN_FREE_BYTES", GIB)))
    free = shutil.disk_usage(root).free
    if additional + reserve > free:
        raise ValueError(f"This complete sequence needs about {(additional + reserve) / GIB:.1f} GB free "
                         f"for import, review and reduction; {free / GIB:.1f} GB is available.")
    return {"frames": frames, "width": width, "height": height, "download_bytes": total_bytes,
            "estimated_download_bytes": estimated_bytes, "derived_bytes": working_bytes,
            "reserve_bytes": reserve, "additional_disk_bytes": additional}
