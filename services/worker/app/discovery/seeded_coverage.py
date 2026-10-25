"""Follow blind transit proposals through additional, native-cadence coverage.

This adds evidence to the original search; it does not replace its candidates.
Catalogue ephemerides and previous classification outcomes are never inputs to
the local period search. Alternative periods are not masked as companions.
"""
import hashlib
import math

import numpy as np

from . import joint, reports, science, screening_execution, screening_policy

VERSION = 'blind-seeded-coverage-1'


def blind_seed(candidate):
    """Whitelist measured timing only, excluding catalogue matches/decisions."""
    result = {}
    for key in ('period_days', 'epoch_btjd', 'duration_hours'):
        value = candidate.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError('Blind follow-up requires finite measured transit timing.')
        result[key] = float(value)
    if result['period_days'] <= 0 or result['duration_hours'] <= 0:
        raise ValueError('Blind follow-up requires positive period and duration.')
    return result


def native_photometry(curves, seed, masks, *, window_days=2.):
    chunks = []
    for curve in curves:
        t, raw, f, e = (np.asarray(curve[k]) for k in ('time', 'raw', 'flux', 'error'))
        good = np.isfinite(t) & np.isfinite(f) & np.isfinite(e) & (f > 0) & (e > 0)
        t, raw, f, e = (a[good] for a in (t, raw, f, e))
        if len(t) < 50:
            continue
        order = np.argsort(t)
        t, raw, f, e = (a[order] for a in (t, raw, f, e))
        protected = abs(science.phase(t, seed['period_days'], seed['epoch_btjd'])) < seed['duration_hours'] / 24
        for peak in masks:
            protected |= abs(science.phase(t, peak['period'], peak['transit_time'])) < peak['duration'] * 1.5
        sectors = np.full(len(t), curve['sector'])
        trend = science.detrend(t, f, sectors, window_days, protected)
        flat, errors = f / trend, e / trend
        included = science.search_cadences(flat)
        if included.sum() < 50:
            continue
        chunks.append(np.column_stack((t, raw, f, flat, errors, sectors, included.astype(int))))
    if not chunks:
        raise ValueError('No usable cadences for blind follow-up.')
    result = np.concatenate(chunks)
    return result[np.argsort(result[:, 0])]


def verify_binned_replay(rows, prepared):
    """Fail explicitly if native checks and the local search use other flux."""
    chunks = []
    for sector in np.unique(rows[:, 5]):
        mask = (rows[:, 5] == sector) & (rows[:, 6] == 1)
        t, f, e = science.bin_series(rows[mask, 0], rows[mask, 3], rows[mask, 4])
        chunks.append(np.column_stack((t, f, e, np.full(len(t), sector))))
    replay = np.concatenate(chunks)
    replay = replay[np.argsort(replay[:, 0])]
    np.testing.assert_array_equal(replay, np.column_stack(prepared))


def follow_seed(curves, candidate, training_span, context, *, checkpoint=None):
    """Return measured alternatives; checkpoint each finished check for resume.

    A checkpoint is partial until the caller persists the returned result.
    Weak signals retain that measured concern and unevaluated diagnostics;
    stronger signals receive complete native flux checks.
    """
    seed = blind_seed(candidate)
    if not math.isfinite(training_span) or training_span <= 0:
        raise ValueError('Blind follow-up requires the discovery time span.')
    t, f, e, _ = joint.prepare(curves, seed)
    peaks, windows = joint.period_peaks(t, f, e, seed, training_span)
    return measure_peaks(curves, seed, peaks, windows, context, checkpoint=checkpoint)


def measure_peaks(curves, seed, peaks, windows, context, *, checkpoint=None, method=VERSION, window_days=2.):
    """Measure saved blind proposals on their own consistently prepared photons.

    This permits bounded additional searches without rerunning old periodograms
    or borrowing native checks from another proposed ephemeris.
    """
    seed = blind_seed(seed)
    masks = [{k: p[k] for k in ('period', 'transit_time', 'duration')} for p in peaks]
    rows = native_photometry(curves, seed, masks, window_days=window_days)
    verify_binned_replay(rows, joint.prepare(curves, seed, masks, window_days=window_days))
    proposals = []
    for peak in peaks:
        proposal = {'period_days': peak['period'], 'epoch_btjd': peak['transit_time'],
                    'epoch_bjd_tdb': peak['transit_time'] + 2457000,
                    'duration_hours': peak['duration'] * 24, 'depth_ppm': peak['depth'] * 1e6,
                    'rank': len(proposals) + 1, 'search_method': method, '_mask_all': False}
        if not any(science.same_signal(c, proposal, rows[:, 0]) for c in proposals):
            proposals.append(proposal)
    named = np.rec.fromarrays(rows.T, names=['time_btjd', 'raw_normalized', 'corrected_normalized',
                                           'detrended_normalized', 'flux_error', 'sector', 'included_in_search'])
    result = {'windows': windows, 'all_peaks': peaks, 'candidates': [],
              'cadence_identity': {'shape': list(rows.shape),
                  'sha256': hashlib.sha256(np.ascontiguousarray(rows).tobytes()).hexdigest()}}
    for proposal in proposals:
        screening_execution.vet_candidate(named, proposal, {**context, 'candidates': [proposal]})
        proposal['decision'] = screening_policy.decide(proposal['vetting'], {'state': 'pending'})
        result['candidates'].append(proposal)
        if checkpoint is not None:
            checkpoint(result)
    return result
