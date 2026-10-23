"""Native discovery admission limits without an additional runtime dependency.

One numerical process uses one CPU. Auto admission allows 1 GiB per process and
keeps 2 GiB available for the computer; this is separate from each search's
3 GiB ceiling. Explicit concurrency still obeys CPU and physical-memory bounds.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys

GIB = 1024 ** 3
HEADROOM_BYTES = 2 * GIB
ADMISSION_BYTES = GIB
PROCESS_MEMORY_BYTES = 3 * GIB
MAX_WORKERS = 32


def _command(arguments):
    try:
        return subprocess.check_output(arguments, text=True, timeout=3, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ''


def cpu_count():
    count = os.cpu_count() or 1
    try:
        count = min(count, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        pass
    return max(1, count)


def memory():
    """Return physical and currently reclaimable bytes, or None when unknown."""
    total = available = None
    if sys.platform == 'darwin':
        try:
            total = int(_command(['/usr/sbin/sysctl', '-n', 'hw.memsize']).strip())
        except ValueError:
            pass
        output = _command(['/usr/bin/vm_stat'])
        page = re.search(r'page size of (\d+) bytes', output)
        pages = dict(re.findall(r'^(Pages (?:free|inactive|speculative)):\s+(\d+)\.?$', output, re.MULTILINE))
        if page and all(name in pages for name in ('Pages free', 'Pages inactive', 'Pages speculative')):
            # Purgeable pages can also be inactive; do not count them twice.
            available = int(page[1]) * sum(map(int, pages.values()))
    elif sys.platform == 'linux':
        try:
            values = {name: int(value) * 1024 for name, value in
                      re.findall(r'^(MemTotal|MemAvailable):\s+(\d+) kB$', Path('/proc/meminfo').read_text(), re.MULTILINE)}
            total, available = values.get('MemTotal'), values.get('MemAvailable')
        except (OSError, ValueError):
            pass
    if total is None:
        try:
            total = int(os.sysconf('SC_PAGE_SIZE')) * int(os.sysconf('SC_PHYS_PAGES'))
        except (AttributeError, OSError, ValueError):
            pass
    total = total if total and total > 0 else None
    available = max(0, min(available, total)) if available is not None and total is not None else None
    return total, available


def resources():
    cpus = cpu_count()
    total, available = memory()
    configured = os.environ.get('EXOPLANET_WORLD_LOCAL_DISCOVERY_WORKERS', '').strip()
    try:
        requested = int(configured) if configured else None
    except ValueError:
        requested = None
    if requested is None:
        memory_slots = max(1, (available - HEADROOM_BYTES) // ADMISSION_BYTES) if available is not None else 1
        workers = min(cpus, memory_slots, MAX_WORKERS)
    else:
        memory_slots = max(1, total // PROCESS_MEMORY_BYTES) if total is not None else 1
        workers = min(max(1, requested), cpus, memory_slots, MAX_WORKERS)
    return {'workers': workers, 'cpu_count': cpus, 'memory_bytes': total,
            'available_memory_bytes': available, 'memory_per_worker_bytes': ADMISSION_BYTES,
            'process_memory_limit_bytes': PROCESS_MEMORY_BYTES, 'memory_headroom_bytes': HEADROOM_BYTES,
            'requested_workers': requested}


def worker_count():
    return resources()['workers']


def evidence_budget(workers):
    """Allow two full searches per worker while respecting custom job budgets."""
    job_bytes = max(128 * 1024**2, int(os.environ.get('EXOPLANET_WORLD_DISCOVERY_JOB_BYTES',
                        os.environ.get('EXORELAY_DISCOVERY_JOB_BYTES', 512 * 1024**2))))
    return max(2 * GIB, workers * 2 * job_bytes)


def available_memory_bytes():
    return memory()[1]


def process_rss_bytes(pid):
    """Resident bytes for admission monitoring, never a virtual-memory estimate."""
    try:
        if sys.platform == 'linux':
            match = re.search(r'^VmRSS:\s+(\d+) kB$', Path(f'/proc/{int(pid)}/status').read_text(), re.MULTILINE)
            return int(match[1]) * 1024 if match else None
        if sys.platform == 'darwin':
            value = _command(['/bin/ps', '-o', 'rss=', '-p', str(int(pid))]).strip()
            return int(value) * 1024 if value else None
    except (OSError, ValueError):
        pass
    return None
