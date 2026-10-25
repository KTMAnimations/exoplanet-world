"""Additive, blind alias-search experiment; not a production review policy.

Keep original search evidence. These measured alternatives still require native
flux vetting and uniform-cohort evaluation before any accuracy claim. Neither a
catalogue period nor a classification is used to select a search window.
"""
import math

import numpy as np
from astropy.timeseries import BoxLeastSquares
from scipy.signal import find_peaks

from .seeded_coverage import blind_seed

VERSION = 'blind-alias-duration-2'
POLICY = {
    'version': VERSION,
    'period_min_days': .3,
    'period_max_days': 60.,
    'alias_factors': [.2, .25, 1 / 3, .5, 2 / 3, 1., 1.5, 2., 3., 4., 5.],
    'duration_hours': [.5, .75, 1., 1.5, 2., 3., 4.5, 6., 8., 12.],
    'maximum_duty_cycle': .2,
    'maximum_phase_drift_fraction': .1,
    'maximum_period_trials_per_band': 200000,
    'maximum_period_trials_per_seed': 1000000,
    'peaks_per_duration_band': 2,
    'scope': 'Local rational-period neighborhoods and 0.5–12 hour templates; not an exhaustive all-period search or a planet classifier.',
}


def search_plan(candidate, training_span, observed_span):
    """Preflight every band, using its shortest template for grid resolution.

    The seed duration bounds period uncertainty; it does not impose a lower
    bound on the transit duration. A cap failure is unresolved coverage, never
    permission to coarsen the grid or count a target as a negative.
    """
    seed = blind_seed(candidate)
    if not all(math.isfinite(s) and s > 0 for s in (training_span, observed_span)):
        raise ValueError('Alias search requires positive finite time spans.')
    duration = seed['duration_hours'] / 24
    templates = np.asarray(POLICY['duration_hours']) / 24
    pmin, pmax = POLICY['period_min_days'], POLICY['period_max_days']
    centers = sorted({seed['period_days'] * factor for factor in POLICY['alias_factors']
                      if pmin <= seed['period_days'] * factor <= pmax})
    bands, trials = [], 0
    for center in centers:
        half = max(center * .002, 2 * duration * center / max(training_span, center))
        low, high = max(pmin, center - half), min(pmax, center + half)
        durations = templates[templates < low * POLICY['maximum_duty_cycle']]
        # Broad templates should not all inherit the shortest duration's cost.
        # Every group independently satisfies the same phase-drift bound.
        for lower, upper in ((0, 1 / 24), (1 / 24, 2 / 24), (2 / 24, 4 / 24), (4 / 24, math.inf)):
            group = durations[(durations >= lower) & (durations < upper)]
            if not len(group):
                continue
            limit = min(group) * low / observed_span * POLICY['maximum_phase_drift_fraction']
            count = max(101, math.ceil((high - low) / limit) + 1)
            trials += count
            if (count > POLICY['maximum_period_trials_per_band']
                    or trials > POLICY['maximum_period_trials_per_seed']):
                raise ValueError('Alias search exceeds the unchanged-resolution trial budget.')
            bands.append({'center': center, 'period_min': low, 'period_max': high,
                          'trials': count, 'period_step': (high - low) / (count - 1),
                          'durations': group.tolist()})
    if not bands:
        raise ValueError('No alias neighborhoods within the declared period coverage.')
    return bands


def period_peaks(t, f, e, candidate, training_span, *, checkpoint=None):
    """Return peaks from every covered duration band without a global top-N cut.

    The caller must deduplicate actual ephemerides and vet their own photons.
    A strong broad feature must not remove a short-duration alternative merely
    because it ranks below the strongest peaks in other search bands.
    """
    bands = search_plan(candidate, training_span, float(np.ptp(t)))
    model = BoxLeastSquares(t, f, e)
    peaks = []
    for number, band in enumerate(bands):
        grid = np.linspace(band['period_min'], band['period_max'], band['trials'])
        power = model.power(grid, np.asarray(band['durations']), objective='likelihood', oversample=20)
        if not np.all(np.isfinite(power.power)):
            raise ValueError('Alias periodogram has non-finite evidence.')
        indices, _ = find_peaks(power.power, distance=5)
        indices = sorted(set(indices) | {int(np.argmax(power.power))},
                         key=lambda i: power.power[i], reverse=True)[:POLICY['peaks_per_duration_band']]
        for i in indices:
            peaks.append({key: float(power[key][i])
                          for key in ('period', 'transit_time', 'duration', 'depth', 'power')} |
                         {'edge': i in {0, len(grid) - 1}, 'band': number,
                          'period_step': band['period_step'], 'period_min': band['period_min'],
                          'period_max': band['period_max']})
        if checkpoint is not None:
            checkpoint(peaks, bands[:number + 1])
    return sorted(peaks, key=lambda p: p['power'], reverse=True), bands
