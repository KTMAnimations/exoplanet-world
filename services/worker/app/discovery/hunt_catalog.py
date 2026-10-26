"""Add measured eclipse windows without extrapolating missing binary geometry."""
from __future__ import annotations

import csv
import hashlib
import io
import math

VERSION = 'kostov-2025-measured-eclipses-1'
TABLE = 'J/ApJS/279/50/table3'
QUERY = ('SELECT TIC,Tmag,Per,"T0-pri","Dur-pri","T0-sec",Phase,"Dur-sec" '
         f'FROM "{TABLE}"')
FIELDS = {'TIC', 'Tmag', 'Per', 'T0-pri', 'Dur-pri', 'T0-sec', 'Phase', 'Dur-sec'}


def number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def extend(data, content):
    """Preserve the original TEBC entries; admit only fully measured new windows.

    Table 3 contains vetted binaries, not the paper's unvetted neural-network
    roster. It gives durations in hours and epochs in BJD - 2457000, but no
    morphology. Narrow, separated eclipses are an applicability selection for
    this residual-dip search, not an inferred detached-binary classification.
    """
    reader = csv.DictReader(io.StringIO(content.decode('utf-8-sig')))
    if not FIELDS <= set(reader.fieldnames or []):
        raise ValueError('The additional binary catalog schema changed.')
    counts = {'rows': 0, 'existing': 0, 'incomplete_or_inapplicable': 0, 'added': 0}
    seen = set()
    for row in reader:
        counts['rows'] += 1
        tic = row['TIC'].strip()
        if not tic.isdigit() or int(tic) <= 0 or tic in seen:
            raise ValueError('Invalid or duplicate additional binary identifier.')
        seen.add(tic)
        if tic in data['binaries']:
            counts['existing'] += 1
            continue
        p, epoch, d1, second, d2 = [number(row[k]) for k in ('Per', 'T0-pri', 'Dur-pri', 'T0-sec', 'Dur-sec')]
        phase = number(row['Phase'])
        valid = (None not in (p, epoch, d1, second, d2, phase) and p >= 1
                 and 0 < epoch < 100000 and 0 < second < 100000 and d1 > 0 and d2 > 0
                 and 0 < phase < 1 and (d1 + d2) / 24 / p < .2)
        if valid:
            measured_phase = ((second - epoch) / p) % 1
            # Published phases are rounded to .01; use the more precise epochs
            # for masking and require agreement, rather than assuming phase .5.
            valid = (abs((measured_phase - phase + .5) % 1 - .5) <= .02
                     and min(measured_phase, 1 - measured_phase) * p > .75 * (d1 + d2) / 24 + .1)
        if not valid:
            counts['incomplete_or_inapplicable'] += 1
            continue
        data['binaries'][tic] = {'period_days': p, 'epoch_btjd': epoch, 'morph': None,
                                'primary_width': d1 / 24 / p, 'secondary_width': d2 / 24 / p,
                                'secondary_phase': measured_phase, 'source': TABLE,
                                'selection': VERSION, 'measured_eclipse_windows': True}
        magnitude = number(row['Tmag'])
        if magnitude is not None:
            data['tmag'].setdefault(tic, magnitude)
        counts['added'] += 1
    if not counts['rows'] or counts['rows'] >= 20000:
        raise ValueError('Additional binary catalog is empty or reached the row limit.')
    return {'status': 'checked', 'version': VERSION, 'table': TABLE,
            'sha256': hashlib.sha256(content).hexdigest(), **counts}
