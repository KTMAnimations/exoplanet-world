"""Lossless, versioned cadence evidence; legacy CSV remains readable/exportable."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile

import numpy as np

from .archive import atomic_json, tic_id

SCHEMA = 1


def _checksum(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def share_identical_table(path):
    """Share immutable sibling NPZ bytes; the caller must own this job's writer.

    Keep every filename, manifest and checksum. Atomic writers detach a later
    replacement from shared bytes. Unsupported hard links retain the full copy.
    """
    path = Path(path)
    original = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(original.st_mode):
        raise ValueError('Cadence evidence must be a regular file.')
    checksum = _checksum(path)
    for sibling in path.parent.glob('*.npz'):
        try:
            candidate = sibling.stat(follow_symlinks=False)
            if (not stat.S_ISREG(candidate.st_mode) or candidate.st_size != original.st_size
                    or (candidate.st_dev, candidate.st_ino) == (original.st_dev, original.st_ino)
                    or _checksum(sibling) != checksum):
                continue
            with tempfile.TemporaryDirectory(dir=path.parent, prefix='.cadence-link-') as temporary:
                linked = Path(temporary) / 'data.npz'
                os.link(sibling, linked, follow_symlinks=False)
                # Verify the linked inode itself: the sibling name may have
                # been replaced between checking its bytes and making the link.
                if not stat.S_ISREG(linked.lstat().st_mode) or _checksum(linked) != checksum:
                    continue
                current = path.stat(follow_symlinks=False)
                if (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) != (
                        original.st_dev, original.st_ino, original.st_size, original.st_mtime_ns):
                    raise ValueError('Cadence evidence changed during storage reuse.')
                os.replace(linked, path)
                break
        except (OSError, NotImplementedError, AttributeError):
            # Space saving must never turn a valid scientific write into a failure.
            continue
    return checksum


def write_table(path, columns, rows, metadata=None):
    path = Path(path).with_suffix('.npz')
    columns = list(columns)
    if not columns or len(set(columns)) != len(columns):
        raise ValueError('Cadence columns must be distinct.')
    values = np.asarray(rows if isinstance(rows, np.ndarray) else list(rows), dtype=np.float64)
    if not values.size:
        values = np.empty((0, len(columns)), dtype=np.float64)
    if values.ndim != 2 or values.shape[1] != len(columns):
        raise ValueError('Cadence data do not match the recorded schema.')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.cadence-')
    try:
        with os.fdopen(fd, 'wb') as stream:
            np.savez_compressed(stream, data=values, columns=np.asarray(columns), schema=np.asarray(SCHEMA))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
    checksum = share_identical_table(path)
    description = {'schema': SCHEMA, 'file': path.name, 'columns': columns, 'dtype': 'float64',
                   'rows': len(values), 'sha256': checksum,
                   'time_system': 'BTJD (BJD_TDB - 2457000)', 'metadata': metadata or {}}
    atomic_json(path.with_suffix('.meta.json'), description)
    return description


def read_table(path):
    path = Path(path)
    binary = path.with_suffix('.npz')
    if binary.exists():
        manifest = binary.with_suffix('.meta.json')
        if manifest.exists():
            expected = json.loads(manifest.read_text())
            if hashlib.sha256(binary.read_bytes()).hexdigest() != expected['sha256']:
                raise ValueError('Cadence evidence failed integrity verification.')
        with np.load(binary, allow_pickle=False) as saved:
            if int(saved['schema']) != SCHEMA:
                raise ValueError('Unsupported cadence schema.')
            values, columns = saved['data'], saved['columns'].tolist()
        if values.dtype != np.float64 or values.ndim != 2 or values.shape[1] != len(columns) or len(set(columns)) != len(columns):
            raise ValueError('Invalid cadence schema.')
        data = np.empty(len(values), dtype=[(str(column), np.float64) for column in columns])
        for i, column in enumerate(columns):
            data[column] = values[:, i]
        return data
    return np.atleast_1d(np.genfromtxt(path.with_suffix('.csv'), delimiter=',', names=True))


def write_curve(directory, tic, columns, rows, metadata=None):
    return write_table(Path(directory) / f'curve-{tic_id(tic)}.npz', columns, rows, metadata)


def read_curve(directory, tic):
    return read_table(Path(directory) / f'curve-{tic_id(tic)}.npz')


def curve_exists(directory, tic):
    base = Path(directory) / f'curve-{tic_id(tic)}'
    return base.with_suffix('.npz').exists() or base.with_suffix('.csv').exists()


def csv_bytes(path):
    """CSV is an export view; never round or downsample retained evidence."""
    path = Path(path)
    if not path.with_suffix('.npz').exists():
        return path.with_suffix('.csv').read_bytes()
    stream = io.StringIO(newline='')
    write_csv(path, stream)
    return stream.getvalue().encode()


def write_csv(path, stream):
    """Write rows incrementally without constructing a full CSV string."""
    path = Path(path)
    if not path.with_suffix('.npz').exists():
        import shutil
        with path.with_suffix('.csv').open(newline='') as source:
            shutil.copyfileobj(source, stream, length=1024 * 1024)
        return
    data = read_table(path)
    writer = csv.writer(stream)
    writer.writerow(data.dtype.names)
    # NumPy scalar stringification can inherit EXOTIC's legacy print options
    # and truncate precision. Python floats retain round-trip precision here.
    writer.writerows(tuple(float(value) for value in row) for row in zip(*(data[name] for name in data.dtype.names)))
