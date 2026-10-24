"""Reusable blind search profiles consolidated from development comparisons.

No profile replaces another's measurements. Native and browser executors can
call the same BLS function with an explicit trend provider; no module-global
scientific function is patched. Independent validation and final alert vetting
are separate from generating these hypotheses.
"""
import hashlib
import json

import numpy as np

from . import science
from .preprocessing import fixed_biweight, periodic_trend, published_trend_model

VERSION = 'tess-search-profiles-1'
BASE_PROFILES = ('original', 'fixed-biweight-quarter-day', 'fixed-biweight-one-day')
PRESERVATION_PROFILES = (*BASE_PROFILES, 'robust-one-day', 'robust-half-day',
                         'upper-biweight-one-day', 'upper-robust-long-events',
                         'upper-cosine-biweight', 'fixed-sho')
PROFILE_OPTIONS = {
    'original': {},
    'fixed-biweight-quarter-day': {'max_signals': 6, 'continue_after_weak': True,
                                   'upper_outlier_sigma': 3., 'trend_days': .25},
    'fixed-biweight-one-day': {'max_signals': 6, 'continue_after_weak': True,
                              'upper_outlier_sigma': 3., 'trend_days': 1.},
    'fixed-sho': {'max_signals': 6, 'continue_after_weak': True, 'upper_outlier_sigma': 3.},
    'robust-one-day': {'max_signals': 6, 'continue_after_weak': True,
                      'trend_sigma': 3., 'trend_iterations': 3, 'trend_days': 1.},
    'robust-half-day': {'max_signals': 6, 'continue_after_weak': True,
                       'trend_sigma': 3., 'trend_iterations': 3, 'trend_days': .5},
    'upper-biweight-one-day': {'max_signals': 6, 'continue_after_weak': True,
                               'upper_outlier_sigma': 3., 'trend_days': 1.},
    'upper-robust-long-events': {'max_signals': 6, 'continue_after_weak': True,
                                'upper_outlier_sigma': 3., 'trend_days': 10., 'trend_sigma': 3.,
                                'trend_iterations': 3, 'max_duration_hours': 24.},
    'upper-cosine-biweight': {'max_signals': 6, 'continue_after_weak': True,
                             'upper_outlier_sigma': 3., 'trend_days': .25},
}


def ordered_arrays(curves):
    arrays = [np.concatenate([c[k] for c in curves]) for k in ('time', 'flux', 'error', 'sector')]
    order = np.argsort(arrays[0])
    return [array[order] for array in arrays]


def input_identity(arrays, known, options):
    digest = hashlib.sha256(json.dumps({'known': known, 'options': options}, sort_keys=True,
                                     separators=(',', ':'), allow_nan=False).encode())
    for value in arrays:
        array = np.ascontiguousarray(value)
        if array.dtype.hasobject:
            raise ValueError('Search arrays cannot contain Python objects.')
        digest.update(array.dtype.str.encode())
        digest.update(str(array.shape).encode())
        digest.update(memoryview(array).cast('B'))
    return digest.hexdigest()


def run_profile(curves, known, options, name, progress=lambda *_: None, *, seed=None):
    if name not in PROFILE_OPTIONS:
        raise ValueError('Unknown search profile: ' + name)
    base = {key: options[key] for key in ('period_min', 'period_max', 'trend_days', 'mask_known')}
    arrays = ordered_arrays(curves)
    time, flux, errors, sectors = arrays
    identity = input_identity(arrays, known, base)
    selected = {**base, **PROFILE_OPTIONS[name]}
    trend, diagnostics = None, None
    if name.startswith('fixed-biweight'):
        trend, diagnostics = fixed_biweight(time, flux, sectors)
    elif name in ('upper-biweight-one-day', 'upper-cosine-biweight'):
        rotation = np.ones(len(time))
        periodic = None
        if name == 'upper-cosine-biweight':
            rotation, periodic = periodic_trend(time, flux, sectors)
            if rotation is None:
                return {'state': 'not_applicable', 'candidates': [], 'search_profile': {
                    'version': VERSION, 'name': name, 'input_identity': identity,
                    'options': selected, 'trend': periodic}}
        trend, diagnostics = published_trend_model(time, rotation)
        if periodic is not None:
            diagnostics['periodic'] = periodic
    elif name == 'fixed-sho':
        if (not seed or seed.get('search_profile', {}).get('name') != 'fixed-biweight-quarter-day'
                or seed['search_profile'].get('input_identity') != identity):
            raise ValueError('SHO requires blind quarter-day proposals from exactly the same input and search scope.')
        from .sho import sho_trend_model
        companions = [c for c in seed['candidates'] if science.credible_companion(c)]
        mask = science.candidate_mask(time, companions)
        trend, diagnostics = sho_trend_model(time, errors, sectors, mask)
        diagnostics['seed'] = {'profile': 'fixed-biweight-quarter-day', 'input_identity': identity,
                               'ranks': [c['rank'] for c in companions]}
    result = science.enhanced_search(curves, known, selected, progress, trend_model=trend)
    result['search_profile'] = {'version': VERSION, 'name': name, 'input_identity': identity,
                                'options': selected, 'trend': diagnostics}
    return result


def iter_group(curves, known, options, *, profiles=PRESERVATION_PROFILES, progress=lambda *_: None,
               completed=None):
    """Run the same declared profiles, preserving successes if another fails.

    A caller may supply validated completed results for interruption recovery.
    Cadence/option identity is checked again here; the artifact owner must also
    verify source, dependencies and result hashes before supplying that cache.
    """
    if len(set(profiles)) != len(profiles) or any(p not in PROFILE_OPTIONS for p in profiles):
        raise ValueError('Declare distinct supported search profiles.')
    if 'fixed-sho' in profiles and ('fixed-biweight-quarter-day' not in profiles
            or profiles.index('fixed-sho') < profiles.index('fixed-biweight-quarter-day')):
        raise ValueError('Run the blind quarter-day profile before SHO.')
    base = {key: options[key] for key in ('period_min', 'period_max', 'trend_days', 'mask_known')}
    identity = input_identity(ordered_arrays(curves), known, base)
    seed = None
    for name in profiles:
        if completed and name in completed:
            saved = completed[name]
            expected = {'version': VERSION, 'name': name, 'input_identity': identity,
                        'options': {**base, **PROFILE_OPTIONS[name]}}
            if any(saved.get('search_profile', {}).get(k) != v for k, v in expected.items()):
                raise ValueError('Completed search profile has different inputs, options or implementation.')
            result = saved
        else:
            try:
                result = run_profile(curves, known, options, name, progress, seed=seed)
            except Exception as error:
                yield name, None, type(error).__name__ + ': ' + str(error)
                continue
        if name == 'fixed-biweight-quarter-day':
            # SHO needs the blind proposals, not a second retained copy of all
            # cadence arrays. Streaming consumers can persist/release each lane.
            seed = {key: result[key] for key in ('candidates', 'search_profile')}
        yield name, result, None


def run_group(curves, known, options, *, profiles=PRESERVATION_PROFILES, progress=lambda *_: None,
              completed=None, checkpoint=lambda *_: None):
    results, failures = {}, {}
    for name, result, error in iter_group(curves, known, options, profiles=profiles,
                                          progress=progress, completed=completed):
        if error is not None:
            failures[name] = error
        else:
            results[name] = result
            checkpoint(name, result)
    return {'state': 'complete' if not failures else 'partial' if results else 'failed',
            'version': VERSION, 'profiles': results, 'failures': failures}
