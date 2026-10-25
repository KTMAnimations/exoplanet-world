"""Checkpointed additional measurements with explicit photometric coverage.

Each call measures one declared collection of sectors and one trend window.
Callers retain original measurements and every other view, including concerns;
a passing campaign is review evidence, never a clean verdict for all campaigns.
"""
import math

import numpy as np

from . import alias_search, joint, science, seeded_coverage

VERSION = 'additional-blind-view-1'


def supported_companions(candidates):
    """Whitelist measured support/timing, without reading catalogue identities."""
    supported = []
    for candidate in candidates:
        try:
            timing = seeded_coverage.blind_seed(candidate)
        except ValueError:
            continue
        metrics = candidate.get('vetting', {}).get('metrics', {})
        snr = candidate.get('snr', metrics.get('MES'))
        events = candidate.get('transits', metrics.get('N_transit'))
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                   and math.isfinite(v) for v in (snr, events)):
            continue
        measured = {**timing, 'snr': float(snr), 'transits': float(events)}
        # This is an optional transit-mask view. Broad stellar variability is
        # not a justification to erase a large fraction of the light curve.
        if science.credible_companion(measured) and timing['duration_hours'] / 24 < .2 * timing['period_days']:
            supported.append(measured)
    return supported


def companion_view(curves, seed, candidates):
    """Exclude supported companion windows, reporting blended/missing events.

    Unmasked evidence must remain available. If a harmonic or overlapping signal
    leaves too few seed events to assess this view, it is explicitly unresolved;
    a mask must never manufacture a negative classification.
    """
    companions = supported_companions(candidates)
    result, coverage, remaining_events = [], [], set()
    for curve in curves:
        time = np.asarray(curve['time'])
        excluded = np.zeros(len(time), dtype=bool)
        for companion in companions:
            excluded |= abs(science.phase(time, companion['period_days'], companion['epoch_btjd'])) < companion['duration_hours'] / 24
        seed_window = abs(science.phase(time, seed['period_days'], seed['epoch_btjd'])) < seed['duration_hours'] / 24
        good = (np.isfinite(time) & np.isfinite(curve['flux']) & np.isfinite(curve['error'])
                & (np.asarray(curve['flux']) > 0) & (np.asarray(curve['error']) > 0))
        use = ~excluded
        remaining_events.update(np.rint((time[use & seed_window & good] - seed['epoch_btjd']) / seed['period_days']).astype(int).tolist())
        result.append({key: np.asarray(curve[key])[use] for key in ('time', 'raw', 'flux', 'error')} |
                      {'sector': curve['sector']})
        coverage.append({'sector': int(curve['sector']), 'input_cadences': len(time),
                         'excluded_cadences': int(excluded.sum()),
                         'excluded_seed_window_cadences': int((excluded & seed_window).sum())})
    return result, {'companions': companions, 'sectors': coverage,
                    'remaining_seed_events': len(remaining_events),
                    'state': 'sufficient' if not companions or len(remaining_events) >= 2
                             else 'insufficient_unblended_seed_events'}


def follow_view(curves, candidate, training_span, context, *, window_days=2., companions=(), checkpoint=None):
    """Search and independently check each distinct measured alternative.

    A runner enforces wall-time limits and saves checkpoints atomically. Return
    state describes execution, not completeness of all scientific diagnostics.
    There is no success-dependent stopping or per-check threshold adjustment.
    """
    if not math.isfinite(window_days) or window_days <= 0:
        raise ValueError('A declared positive finite trend window is required.')
    seed = seeded_coverage.blind_seed(candidate)
    selected, masking = companion_view(curves, seed, companions)
    result = {'method': VERSION, 'state': 'searching', 'window_days': window_days,
              'sectors': sorted({int(c['sector']) for c in curves}), 'seed': seed,
              'masking': masking, 'alternatives': [], 'bands': []}
    def publish():
        if checkpoint is not None:
            checkpoint(result)
    if masking['state'] != 'sufficient':
        result['state'] = 'insufficient_unblended_coverage'
        publish()
        return result
    publish()
    t, f, e, _ = joint.prepare(selected, seed, window_days=window_days)
    def searched(peaks, bands):
        result.update(peaks=peaks, bands=bands)
        publish()
    peaks, bands = alias_search.period_peaks(t, f, e, seed, training_span, checkpoint=searched)
    result.update(state='checking', peaks=peaks, bands=bands)
    seen = []
    for peak in peaks:
        proposal = {'period_days': peak['period'], 'epoch_btjd': peak['transit_time'],
                    'duration_hours': peak['duration'] * 24}
        if any(science.same_signal(proposal, previous, t) for previous in seen):
            continue
        seen.append(proposal)
        entry = {'peak': peak, 'state': 'checking'}
        result['alternatives'].append(entry)
        publish()
        def measured(value):
            entry['native'] = value
            publish()
        value = seeded_coverage.measure_peaks(selected, seed, [peak], bands, context,
            checkpoint=measured, method=VERSION, window_days=window_days)
        entry.update(state='complete', native=value)
        publish()
    result['state'] = 'complete'
    publish()
    return result
