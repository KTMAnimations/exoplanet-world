"""Conservative display groups for repeated campaign transit hypotheses.

Groups describe agreement on shared observations, not proof of one planet.
Every hypothesis and assessment remains independently addressable. No catalog
labels, probability thresholds, averaged measurements or mixed checks are used.
The event-overlap test follows the existing search matcher, but is evaluated on
shared observed campaigns rather than extrapolating a short fit over all years.
"""
import math

import numpy as np

from .science import candidate_mask

VERSION = 'shared-campaign-hypotheses-1'


def _ephemeris(row):
    candidate = row['ephemeris']
    values = [candidate.get(k) for k in ('period_days', 'epoch_btjd', 'duration_hours')]
    if any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
        raise ValueError('Each hypothesis needs a finite measured ephemeris')
    period, _, duration = values
    if period <= 0 or not 0 < duration / 24 < period:
        raise ValueError('Invalid measured period or duration')
    return candidate


def _observations(row, coverage):
    sectors = row['sectors']
    if (not sectors or len(set(sectors)) != len(sectors) or
            any(not isinstance(s, (int, float)) or not math.isfinite(s) or s < 1 or int(s) != s
                for s in sectors)):
        raise ValueError('Declare distinct observed sectors')
    source = coverage[row['extraction']]
    selected = {}
    for sector in sectors:
        times = np.asarray(source[int(sector)], dtype=float)
        if times.ndim != 1 or not len(times) or not np.isfinite(times).all():
            raise ValueError('Missing or invalid observed timestamps')
        selected[int(sector)] = np.unique(times)
    return selected


def _event_count(times, candidate, mask):
    cycles = np.rint((times[mask] - candidate['epoch_btjd']) / candidate['period_days'])
    _, counts = np.unique(cycles, return_counts=True)
    return int(np.sum(counts >= 2))


def _overlap(first, second, first_times, second_times):
    a, b, sectors = [], [], []
    for sector in sorted(first_times.keys() & second_times.keys()):
        x, y = first_times[sector], second_times[sector]
        low, high = max(x[0], y[0]), min(x[-1], y[-1])
        if high <= low:
            continue
        x, y = x[(x >= low) & (x <= high)], y[(y >= low) & (y <= high)]
        if not len(x) or not len(y):
            continue
        a.append(x)
        b.append(y)
        sectors.append(sector)
    if not sectors:
        return None
    # Evaluate each extraction's grid independently. Alternate reductions and
    # different cadences never fabricate extra observed transits by pooling.
    grids = [np.unique(np.concatenate(a)), np.unique(np.concatenate(b))]
    span = max(float(np.ptp(t)) for t in grids)
    p, q = first['period_days'], second['period_days']
    duration = min(first['duration_hours'], second['duration_hours']) / 24
    if abs(p - q) * span / min(p, q) > duration:
        return None
    evidence = []
    for times in grids:
        x = candidate_mask(times, [first], padding=.5)
        y = candidate_mask(times, [second], padding=.5)
        events = [_event_count(times, first, x), _event_count(times, second, y)]
        if min(events) < 2:
            return None
        fraction = float(np.sum(x & y) / min(np.sum(x), np.sum(y)))
        if fraction < .8:
            return None
        evidence.append({'overlap_fraction': fraction, 'supported_events': events,
                         'distinct_cadences': len(times)})
    return {'shared_sectors': sectors, 'shared_span_days': span, 'grids': evidence}


def group_hypotheses(hypotheses, coverage):
    """Return deterministic anchor/member IDs without deleting input evidence.

    Prefer the longest observed span, then more sectors and higher measured SNR.
    Each member must match the anchor directly; chains of pairwise matches do
    not merge groups. Disjoint observations cannot establish a match by
    themselves. A wider-coverage anchor can relate each narrower observation.
    """
    identities = set()
    prepared = []
    observation_cache = {}
    for row in hypotheses:
        identity = row['id']
        if not isinstance(identity, str) or not identity or identity in identities:
            raise ValueError('Hypothesis IDs must be unique nonempty strings')
        identities.add(identity)
        candidate = _ephemeris(row)
        key = (row['extraction'], tuple(sorted(row['sectors'])))
        if key not in observation_cache:
            observation_cache[key] = _observations(row, coverage)
        times = observation_cache[key]
        span = max(t[-1] for t in times.values()) - min(t[0] for t in times.values())
        snr = row.get('snr', 0)
        snr = float(snr) if isinstance(snr, (float, int)) and math.isfinite(snr) else 0.
        prepared.append(((-span, -len(times), -snr, identity), row, candidate, times))
    prepared.sort(key=lambda item: item[0])
    groups = []
    anchors = []
    for _, row, candidate, times in prepared:
        for index, (anchor, anchor_times) in enumerate(anchors):
            evidence = _overlap(anchor, candidate, anchor_times, times)
            if evidence is not None:
                groups[index]['member_ids'].append(row['id'])
                groups[index]['links'].append({'member_id': row['id'], **evidence})
                break
        else:
            anchors.append((candidate, times))
            groups.append({'anchor_id': row['id'], 'member_ids': [row['id']], 'links': []})
    for group in groups:
        group['member_ids'].sort()
        group['links'].sort(key=lambda link: link['member_id'])
    return {'version': VERSION, 'input_hypotheses': len(hypotheses), 'groups': groups,
            'scope': 'Related hypotheses on shared observations; keep every member and its complete assessments. Groups do not certify unique physical planets.'}
