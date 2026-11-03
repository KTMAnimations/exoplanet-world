"""Bounded full-table reads with an independent official VizieR mirror."""
from __future__ import annotations

import csv
import io

from . import archive
from .archive import ArchiveError

TAP = 'https://tapvizier.cds.unistra.fr/TAPVizieR/tap/sync'
MIRROR = 'https://vizier.idia.ac.za/viz-bin/asu-tsv'
LIMIT = 20000


def mirror_csv(content, table, columns):
    text = content.decode('utf-8-sig')
    if f'#Name: {table}' not in text or 'QUERY_STATUS=ERROR' in text or 'OVERFLOW' in text:
        raise ArchiveError('The binary catalog mirror returned an incomplete table.')
    lines = [line for line in text.splitlines() if line.strip() and not line.startswith('#')]
    reader = csv.reader(lines, delimiter='\t')
    header = next(reader, [])
    if header != columns:
        raise ArchiveError('The binary catalog mirror schema changed.')
    next(reader, None)  # ASU units, then the dashed separator.
    separator = next(reader, [])
    if len(separator) != len(columns) or any(not value or set(value) != {'-'} for value in separator):
        raise ArchiveError('The binary catalog mirror has no table separator.')
    rows = list(reader)
    if not rows or len(rows) >= LIMIT or any(len(row) != len(columns) for row in rows):
        raise ArchiveError('The binary catalog mirror returned an empty or truncated table.')
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(header)
    writer.writerows([[value.strip() for value in row] for row in rows])
    return output.getvalue().encode()


def table_csv(query, table, columns):
    try:
        return archive.request_bytes(TAP, params={'request': 'doQuery', 'lang': 'ADQL', 'format': 'csv',
            'query': query, 'MAXREC': LIMIT}, max_bytes=16 * 1024**2, timeout=30)
    except ArchiveError:
        content = archive.request_bytes(MIRROR, params={'-source': table, '-out': ','.join(columns), '-out.max': LIMIT},
                                max_bytes=16 * 1024**2, timeout=30)
        return mirror_csv(content, table, columns)
