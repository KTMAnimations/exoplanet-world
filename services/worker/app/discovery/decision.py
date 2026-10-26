"""Explicit scientific states and actionable, uncertainty-bounded follow-up.

This describes evidence gaps; it neither confirms planets nor estimates a
planet probability. Queue execution states remain separate from these states.
"""
from __future__ import annotations

import hashlib
import json
import math

import numpy as np

VERSION = 'investigation-decision-1'


def valid_covariance(value):
    try:
        matrix = np.asarray(value, dtype=float)
        return bool(matrix.shape == (2, 2) and np.isfinite(matrix).all()
                    and np.allclose(matrix, matrix.T, rtol=1e-10, atol=1e-20)
                    and np.linalg.eigvalsh(matrix).min() >= 0)
    except (ValueError, TypeError, np.linalg.LinAlgError):
        return False


def observing_windows(eph, depth_ppm, *, now_bjd=None, horizon_days=30, limit=8):
    """BJD_TDB windows, including three-sigma timing and one duration of baseline.

    These are ephemeris opportunities, not site visibility or purchased telescope
    time. Aliases/invalid covariances do not acquire invented precise windows.
    """
    if not valid_covariance(eph.get('covariance')):
        return {'status': 'not_evaluated', 'reason': 'A bounded epoch/period covariance is required.', 'windows': []}
    period, epoch, duration = (eph.get(k) for k in ('period', 'epoch', 'duration'))
    if any(not isinstance(v, (float, int)) or not math.isfinite(v) for v in (period, epoch, duration)) or not 0 < duration < period:
        return {'status': 'not_evaluated', 'reason': 'Usable transit timing is required.', 'windows': []}
    if now_bjd is None:
        from astropy.time import Time
        now_bjd = float(Time.now().tdb.jd)
    first = math.ceil((now_bjd - epoch) / period)
    covariance = np.asarray(eph['covariance'])
    windows = []
    for cycle in range(first, first + limit):
        mid = epoch + cycle * period
        if mid > now_bjd + horizon_days:
            break
        vector = np.array([1., cycle])
        sigma = float(np.sqrt(max(0., vector @ covariance @ vector)))
        guard = 3 * sigma
        windows.append({'mid_bjd_tdb': mid, 'start_bjd_tdb': mid - duration / 2 - guard,
                        'end_bjd_tdb': mid + duration / 2 + guard,
                        'baseline_start_bjd_tdb': mid - 1.5 * duration - guard,
                        'baseline_end_bjd_tdb': mid + 1.5 * duration + guard,
                        'timing_sigma_minutes': sigma * 1440,
                        'timing_resolved': guard < duration / 2})
    return {'status': 'predicted', 'time_reference': 'BJD_TDB', 'ephemeris_source': eph.get('source'),
            'horizon_days': horizon_days, 'windows': windows,
            'required_precision_on_depth_ppm': depth_ppm / 5 if depth_ppm is not None and depth_ppm > 0 else None,
            'precision_interpretation': 'Nominal precision on the combined transit depth for a 5-sigma measurement; not a per-exposure noise requirement.',
            'purpose': 'Measure recurrence and locate the dimming source; distinguish a target transit from a nearby eclipse.',
            'limitations': 'Site visibility, weather, transit timing variations and unlisted period aliases are not predicted.'}


def assess(result, candidate, pixels, archive, summary):
    from .archive_checks import ephemeris
    checks = summary['checks']
    gaps = [{'check': r['key'], 'status': r['status'], 'reason': r['finding']} for r in checks
            if r['status'] not in {'clear', 'available', 'none'}]
    concerns = [g for g in gaps if g['status'] in {'concern', 'known'}]
    nearby = next((r for r in checks if r['key'] == 'nearby'), None)
    if summary['state'] == 'reported':
        state = 'previously_reported'
    elif concerns:
        state = 'flagged'
    elif pixels.get('status') != 'clear' or nearby and nearby['status'] != 'clear':
        state = 'source_unresolved'
    elif gaps or result.get('catalog_timing', {}).get('status', 'clear') != 'clear':
        state = 'awaiting_data'
    else:
        state = 'supported'
    actions = []
    for gap in gaps:
        actions.append({'check': gap['check'], 'reason': gap['reason'],
                        'action': 'retry_archive' if gap['status'] == 'unavailable' else
                                  'resolve_source' if gap['check'] in {'pixels', 'nearby'} else 'gather_evidence',
                        'automatic': gap['status'] == 'unavailable'})
    if not summary['novelty_verified']:
        actions.append({'check': 'novelty', 'action': 'literature_and_catalog_coverage', 'automatic': False,
                        'reason': 'Catalog absence does not establish an unreported planet; publication/literature coverage remains incomplete.'})
    depth = candidate.get('depth_ppm')
    windows = (observing_windows(ephemeris(result, candidate), depth)
               if all(candidate.get(k) is not None for k in ('period_days', 'epoch_btjd', 'duration_hours'))
               else {'status': 'not_evaluated', 'reason': 'Usable transit timing is required.', 'windows': []})
    key = hashlib.sha256(json.dumps({'policy': VERSION, 'source': result.get('products', []),
        'checks': checks, 'period': candidate.get('period_days'), 'epoch': candidate.get('epoch_btjd'),
        'archive_policy': (archive or {}).get('version')}, sort_keys=True, allow_nan=False).encode()).hexdigest()
    return {'version': VERSION, 'science_state': state, 'evidence_key': key, 'evidence_gaps': gaps,
            'next_actions': actions, 'followup_plan': windows,
            'interpretation': 'Scientific screening state, not planet confirmation or verified novelty.'}
