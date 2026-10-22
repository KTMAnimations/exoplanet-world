"""Lossless, versioned cadence evidence; legacy CSV remains readable/exportable."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile

import numpy as np

from .archive import atomic_json, tic_id

SCHEMA = 1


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
    description = {'schema': SCHEMA, 'file': path.name, 'columns': columns, 'dtype': 'float64',
                   'rows': len(values), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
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
