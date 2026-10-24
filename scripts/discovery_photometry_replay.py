"""Rebuild saved search photometry, accepting only exact cadence-hash equality.

The owner must validate source, numerical dependencies, input and method hashes
before calling. Published candidate windows (including duplicate attempts) are
enough to reconstruct the final trend; BLS and timing fits are not repeated.
This is an execution shortcut, never a new detrending or measurement policy.
"""
import hashlib

import numpy as np

from app.discovery import science
from app.discovery import search_profiles as profiles
from app.discovery.preprocessing import fixed_biweight, periodic_trend, published_trend_model


def require(condition, message):
    if not condition:
        raise ValueError(message)


def identity(rows):
    return {'shape': list(rows.shape), 'dtype': rows.dtype.str,
            'sha256': hashlib.sha256(np.ascontiguousarray(rows).tobytes()).hexdigest()}


def replay(curves, known, options, record, *, seed=None):
    require(record['state'] == 'complete', 'Only completed measurements can be replayed')
    require(not options.get('mask_known'), 'This replay supports blind searches only')
    result, name = record['result'], record['profile']
    labels = [int(np.asarray(c['sector']).flat[0]) for c in curves]
    require(len(labels) == len(set(labels)), 'Duplicate source sectors')
    require(set(labels) == set(record['sectors']), 'Changed measured sectors')
    arrays = [np.concatenate([c[k] for c in curves]) for k in ('time', 'flux', 'raw', 'error', 'sector')]
    order = np.argsort(arrays[0])
    time, original, raw, error, sectors = [a[order] for a in arrays]
    initial_mask = np.zeros(len(time), dtype=bool)
    final_mask = initial_mask.copy()
    selected_trend = science.detrend
    if name == 'baseline-reference':
        selected = options
    else:
        require(name in profiles.PROFILE_OPTIONS, 'Unsupported replay profile')
        base = {k: options[k] for k in ('period_min', 'period_max', 'trend_days', 'mask_known')}
        input_hash = profiles.input_identity(profiles.ordered_arrays(curves), known, base)
        selected = {**base, **profiles.PROFILE_OPTIONS[name]}
        expected = {'version': profiles.VERSION, 'name': name, 'input_identity': input_hash, 'options': selected}
        require(all(result['search_profile'].get(k) == v for k, v in expected.items()),
                'Changed profile inputs or options')
        if name.startswith('fixed-biweight'):
            selected_trend, _ = fixed_biweight(time, original, sectors)
        elif name in ('upper-biweight-one-day', 'upper-cosine-biweight'):
            rotation = np.ones(len(time))
            if name == 'upper-cosine-biweight':
                rotation, _ = periodic_trend(time, original, sectors)
                require(rotation is not None, 'Previously completed periodic trend is now unavailable')
            selected_trend, _ = published_trend_model(time, rotation)
        elif name == 'fixed-sho':
            require(seed is not None and seed.get('search_profile', {}).get('name') == 'fixed-biweight-quarter-day'
                    and seed['search_profile'].get('input_identity') == input_hash, 'Changed SHO seed')
            from app.discovery.sho import sho_trend_model
            companions = [c for c in seed['candidates'] if science.credible_companion(c)]
            selected_trend, _ = sho_trend_model(time, error, sectors, science.candidate_mask(time, companions))
        upper_sigma = selected.get('upper_outlier_sigma')
        if upper_sigma is not None:
            from lightkurve import LightCurve
            _, bright = LightCurve(time=time, flux=original).remove_outliers(
                sigma_lower=np.inf, sigma_upper=float(upper_sigma), return_mask=True)
            initial_mask |= bright
    windows = []
    for candidate in result['candidates']:
        windows.append(candidate)
        windows.extend(candidate.get('duplicate_peaks', []))
    final_mask |= science.candidate_mask(time, windows)
    if name == 'baseline-reference':
        trend = selected_trend(time, original, sectors, options['trend_days'], final_mask)
    else:
        kwargs = {'sigma': np.inf if selected.get('trend_sigma') is None else float(selected['trend_sigma']),
                  'niters': min(5, max(1, int(selected.get('trend_iterations', 1))))}
        # Fixed filters cache their first call. Initialize with the original
        # pre-search mask before replaying the final protected-window mask.
        selected_trend(time, original, sectors, selected['trend_days'], initial_mask, **kwargs)
        trend = selected_trend(time, original, sectors, selected['trend_days'], final_mask | initial_mask, **kwargs)
    flux, errors = original / trend, error / trend
    valid = science.search_cadences(flux) & ~initial_mask
    rows = np.column_stack((time, raw, original, flux, errors, sectors, valid.astype(int)))
    require(identity(rows) == result['cadence_identity'], 'Replayed photons differ from the saved measurement')
    return rows
