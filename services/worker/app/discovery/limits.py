"""Conservative budgets shared by the scheduler and scientific subprocess."""
from pathlib import Path
import shutil

MIB = 1024 ** 2
GIB = 1024 ** 3
CACHE_BYTES = 512 * MIB
EVIDENCE_BYTES = 2 * GIB
JOB_BYTES = 128 * MIB
FILE_BYTES = 64 * MIB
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
    from .archive import root
    return disk_bytes([root() / 'jobs', root() / 'shared', root() / 'surveys'])


def check_capacity(reserve=JOB_BYTES):
    from .archive import root, trim_cache
    trim_cache()
    if evidence_bytes() + reserve > EVIDENCE_BYTES:
        raise CapacityError('Discovery storage limit reached.')
    if shutil.disk_usage(root()).free < FREE_BYTES + reserve:
        raise CapacityError('Discovery is waiting for free disk space.')
