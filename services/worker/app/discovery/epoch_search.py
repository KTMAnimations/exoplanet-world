"""Measured-event phase proposals, additive to the unrestricted alias search.

This experiment uses no catalog ephemerides, labels or fitted-classifier scores.
The caller retains both proposal sets and vets each distinct ephemeris natively.
"""
from fractions import Fraction

import numpy as np
from scipy.signal import find_peaks

from . import alias_search, epoch_bls
from .seeded_coverage import blind_seed

VERSION = 'measured-epoch-alias-1'


def anchors(candidate, center):
    seed = blind_seed(candidate)
    factor = Fraction(center / seed['period_days']).limit_denominator(5)
    if (factor.numerator > 5
            or not np.isclose(float(factor), center / seed['period_days'], rtol=1e-12, atol=0)):
        raise ValueError('Epoch search requires a declared rational alias.')
    # n/d aliases have n possible alignments of the measured seed events. A
    # multiplied period must not assume the initial epoch was the real cycle.
    return [seed['epoch_btjd'] + j * seed['period_days'] for j in range(factor.numerator)]


def period_peaks(t, f, e, candidate, training_span, *, checkpoint=None):
    seed = blind_seed(candidate)
    bands = alias_search.search_plan(seed, training_span, float(np.ptp(t)))
    peaks, completed = [], []
    for number, original in enumerate(bands):
        band = {**original, 'phase_anchors': anchors(seed, original['center']),
                'epoch_half_window_days': seed['duration_hours'] / 24, 'method': VERSION}
        grid = np.linspace(band['period_min'], band['period_max'], band['trials'])
        power = epoch_bls.power(t, f, e, grid, band['durations'],
                                band['phase_anchors'], band['epoch_half_window_days'])
        finite = np.isfinite(power.power)
        if np.any(finite):
            indices, _ = find_peaks(power.power, distance=5)
            indices = sorted({i for i in indices if finite[i]} | {int(np.argmax(power.power))},
                             key=lambda i: power.power[i], reverse=True)[:alias_search.POLICY['peaks_per_duration_band']]
            for i in indices:
                peaks.append({key: float(power[key][i])
                              for key in ('period', 'transit_time', 'duration', 'depth', 'power')} |
                             {'edge': i in {0, len(grid) - 1}, 'band': number,
                              'period_step': band['period_step'], 'period_min': band['period_min'],
                              'period_max': band['period_max'], 'method': VERSION})
        # Empty permitted phases are coverage evidence, never a negative label.
        completed.append({**band, 'finite_trials': int(np.sum(finite))})
        if checkpoint is not None:
            checkpoint(peaks, completed)
    return sorted(peaks, key=lambda p: p['power'], reverse=True), completed
