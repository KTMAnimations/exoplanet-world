"""Conservative budgets shared by the scheduler and scientific subprocess."""
from pathlib import Path
import os
import shutil

MIB = 1024 ** 2
GIB = 1024 ** 3
CACHE_BYTES = 512 * MIB
EVIDENCE_BYTES = max(2 * GIB, int(os.environ.get('EXOPLANET_WORLD_DISCOVERY_EVIDENCE_BYTES', os.environ.get('EXORELAY_DISCOVERY_EVIDENCE_BYTES', 2 * GIB))))
JOB_BYTES = max(128 * MIB, int(os.environ.get('EXOPLANET_WORLD_DISCOVERY_JOB_BYTES', os.environ.get('EXORELAY_DISCOVERY_JOB_BYTES', 512 * MIB))))
FILE_BYTES = max(32 * MIB, int(os.environ.get('EXOPLANET_WORLD_DISCOVERY_FILE_BYTES', os.environ.get('EXORELAY_DISCOVERY_FILE_BYTES', 128 * MIB))))
FREE_BYTES = 2 * GIB
RETRY_SECONDS = 300


class CapacityError(ValueError):
    pass


def disk_bytes(paths):
    # Legacy scientific snapshots use hard links; count their storage once.
    files = {}
    for base in paths:
        for path in Path(base).rglob('*'):
            try:
                if path.is_file() and not path.is_symlink():
                    stat = path.stat()
                    files[(stat.st_dev, stat.st_ino)] = stat.st_size
            except FileNotFoundError:
                continue
    return sum(files.values())


def evidence_bytes():
    from .ledger import evidence_bytes as indexed_bytes
    return indexed_bytes()


def check_capacity(reserve=JOB_BYTES, job_id=None):
    from .archive import root, trim_cache
    trim_cache()
    from . import ledger
    if job_id is not None:
        if shutil.disk_usage(root()).free < FREE_BYTES + reserve:
            raise CapacityError('Discovery is waiting for free disk space.')
        ledger.reserve(job_id, reserve, EVIDENCE_BYTES)
        return
    if evidence_bytes() + ledger.reserved_bytes() + reserve > EVIDENCE_BYTES:
        raise CapacityError('Discovery storage limit reached.')
    if shutil.disk_usage(root()).free < FREE_BYTES + reserve:
        raise CapacityError('Discovery is waiting for free disk space.')
