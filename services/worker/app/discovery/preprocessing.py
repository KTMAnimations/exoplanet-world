"""Explicit supplemental trend models with unchanged input photons.

These models generate search hypotheses. Their filtered residuals and formal
measurement errors are not a posterior probability that a planet exists.
"""
import numpy as np


def fixed_biweight(expected_time, expected_flux, expected_sectors):
    """Use the released Wotan filter once, before iterative search masks.

    Repeated masking can exhaust short sliding windows. Preserve the initial
    trend and let the search exclude previously proposed events separately.
    """
    import wotan
    expected_time, expected_flux, expected_sectors = [np.asarray(v).copy() for v in
                                                    (expected_time, expected_flux, expected_sectors)]
    cached = None
    report = {'implementation': 'Wotan biweight', 'refit_after_search_masks': False, 'evaluations': []}

    def trend(time, flux, sectors, window_days=2., mask=None, **kwargs):
        nonlocal cached
        if not all(np.array_equal(actual, expected) for actual, expected in
                   ((time, expected_time), (flux, expected_flux), (sectors, expected_sectors))):
            raise ValueError('Fixed trend inputs changed their cadence identity.')
        if cached is not None:
            return cached
        baseline = np.ones(len(flux))
        for sector in np.unique(sectors):
            use = sectors == sector
            _, base = wotan.flatten(time[use], flux[use], method='biweight',
                window_length=window_days, break_tolerance=.5, return_trend=True,
                mask=mask[use] if mask is not None else None)
            baseline[use] = base
        invalid = ~np.isfinite(baseline) | (baseline <= 0)
        report['evaluations'].append({'masked_cadences': int(np.sum(mask)) if mask is not None else 0,
                                      'nonfinite_trend_cadences': int(np.sum(~np.isfinite(baseline)))})
        if np.any(invalid):
            raise ValueError('Fixed biweight produced an unsupported trend; original observations remain available.')
        cached = baseline
        return cached

    return trend, report


def periodic_trend(t, original, sectors):
    """Trial cosine model for strong variability, preserving other profiles.

    SHERLOCK explicitly warns against indiscriminate automatic detrending. The
    FAP below is Astropy's white-noise approximation, not a rotation probability
    or a planetary classification. Unsupported/weak trials are recorded.
    """
    import numpy as np
    from astropy.timeseries import LombScargle
    from lightkurve import LightCurve
    _, bright = LightCurve(time=t, flux=original).remove_outliers(sigma_lower=np.inf, sigma_upper=3, return_mask=True)
    ls = LombScargle(t[~bright], original[~bright])
    frequency, power = ls.autopower(minimum_frequency=1 / 15, maximum_frequency=1 / .05, samples_per_peak=10)
    if not np.isfinite(power).any():
        return None, {'status': 'not_applicable', 'reason': 'No finite periodic-variability measurement.'}
    idx = int(np.nanargmax(power)); period = float(1 / frequency[idx])
    # The fast periodogram can slightly exceed unit normalized power for a
    # very strong sinusoid. Recompute this peak with Astropy's exact evaluator
    # before a significance calculation; do not interpret a NaN as weak data.
    peak_power = float(ls.power(float(frequency[idx]), method='cython'))
    if 1 < peak_power <= 1 + 1e-10:
        peak_power = 1.
    diagnostics = {'trial_period_days': period, 'normalized_peak_power': peak_power,
                   'scope': 'Supplemental variability model; no stellar rotation or planet classification asserted.'}
    cadence = float(np.median(np.diff(t)[np.diff(t) > 0]))
    window = period * .25
    if window < 3 * max(.5 / 24, 2 * cadence):
        return None, {**diagnostics, 'status': 'not_applicable', 'reason': 'Trial trend window is shorter than three minimum transit templates.'}
    for sector in np.unique(sectors):
        indices = np.flatnonzero(sectors == sector)
        for block in np.split(indices, np.flatnonzero(np.diff(t[indices]) > .5) + 1):
            if len(block) and np.ptp(t[block]) / window > 512:
                return None, {**diagnostics, 'status': 'not_applicable', 'reason': 'Cosine model exceeds its declared 512-degree bound.'}
    if not 0 <= peak_power <= 1:
        return None, {**diagnostics, 'status': 'not_applicable', 'reason': 'Periodic-variability significance could not be evaluated.'}
    fap = float(ls.false_alarm_probability(peak_power, minimum_frequency=1 / 15, maximum_frequency=1 / .05))
    diagnostics['white_noise_false_alarm_probability'] = fap
    if not np.isfinite(fap) or fap > .001:
        return None, {**diagnostics, 'status': 'not_applicable', 'reason': 'Strong periodic variability not measured.'}
    import wotan
    trend = np.ones(len(t))
    for sector in np.unique(sectors):
        use = sectors == sector
        _, base = wotan.flatten(t[use], original[use], method='cosine', window_length=window,
            break_tolerance=.5, robust=True, return_trend=True, mask=bright[use])
        trend[use] = base
    return trend, {**diagnostics, 'status': 'complete'}

def published_trend_model(expected_time, rotation_trend, *, refit=True):
    """Isolate fixed published filtering from repeated native trend fitting.

    A masked interval longer than a sliding window can leave no observations
    from which to estimate its trend. Fixed filtering preserves the initial
    trend, while search masks still exclude previously proposed signals. This
    is a supplemental comparison; neither missing values nor original data
    are filled or removed to force a result.
    """
    import numpy as np
    import wotan
    cached = None
    diagnostics = {'refit_after_search_masks': refit, 'evaluations': []}

    def trend(time_values, values, labels, window_days=2., mask=None, **kwargs):
        nonlocal cached
        if not np.array_equal(time_values, expected_time):
            raise ValueError('Trend inputs changed their cadence identity.')
        if cached is not None and not refit:
            return cached
        baseline = np.ones(len(values))
        for sector in np.unique(labels):
            use = labels == sector
            _, base = wotan.flatten(time_values[use], values[use] / rotation_trend[use], method='biweight',
                window_length=window_days, break_tolerance=.5, return_trend=True,
                mask=mask[use] if mask is not None else None)
            baseline[use] = rotation_trend[use] * base
        diagnostics['evaluations'].append({'masked_cadences': int(np.sum(mask)) if mask is not None else 0,
                                          'nonfinite_trend_cadences': int(np.sum(~np.isfinite(baseline)))})
        cached = baseline
        return baseline

    return trend, diagnostics
