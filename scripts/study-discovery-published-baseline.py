#!/usr/bin/env python3
"""Development comparison of published filtering on identical retained photons.

Use the original, completed recall-study inputs. Published planet timings never
enter a search. This compares released Wotan preprocessing with native BLS;
full TLS/quorum component replays are separate. It is not an independent test or
a claim that this reproduces every stage of SHERLOCK.
"""
import argparse
import hashlib
from importlib.metadata import version
import json
import multiprocessing as mp
import os
from pathlib import Path
import sys
import time

PROFILES = {
    'original': {'method': 'lightkurve', 'options': {}},
    # Isolate search depth from filtering: multi-planet systems may contain
    # more than the original three proposals. Keep this comparison opt-in.
    'original-deep': {'method': 'lightkurve', 'opt_in': True, 'options': {}},
    'upper-robust-one-day': {'method': 'lightkurve', 'options': {'upper_outlier_sigma': 3., 'trend_days': 1., 'trend_sigma': 3., 'trend_iterations': 3}},
    'upper-biweight-quarter-day': {'method': 'biweight', 'options': {'upper_outlier_sigma': 3., 'trend_days': .25}},
    'upper-biweight-one-day': {'method': 'biweight', 'options': {'upper_outlier_sigma': 3., 'trend_days': 1.}},
    'upper-robust-long-events': {'method': 'lightkurve', 'options': {'upper_outlier_sigma': 3., 'trend_days': 10., 'trend_sigma': 3., 'trend_iterations': 3, 'max_duration_hours': 24.}},
    'upper-cosine-biweight': {'method': 'cosine-biweight', 'options': {'upper_outlier_sigma': 3., 'trend_days': .25}},
    'fixed-biweight-quarter-day': {'method': 'biweight', 'refit_trend': False, 'options': {'upper_outlier_sigma': 3., 'trend_days': .25}},
    'fixed-biweight-one-day': {'method': 'biweight', 'refit_trend': False, 'options': {'upper_outlier_sigma': 3., 'trend_days': 1.}},
    'fixed-cosine-biweight': {'method': 'cosine-biweight', 'refit_trend': False, 'options': {'upper_outlier_sigma': 3., 'trend_days': .25}},
    'fixed-sho': {'method': 'sho', 'options': {'upper_outlier_sigma': 3.}},
}
PREPARED_INPUTS = False
SOURCE_SHA256 = None


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, data):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def source_digest(root):
    files = {str(p.relative_to(root)): digest(p) for p in sorted(root.rglob('*.py'))}
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def resume_profiles(folder, result):
    """A profile checkpoint is reusable only with identical data and code."""
    checkpoint = folder / 'checkpoint.json'
    if not checkpoint.exists():
        return {}
    saved = json.loads(checkpoint.read_text())
    for key in ('tic', 'partition', 'input_sha256', 'case_sha256', 'harness_sha256',
                'source_sha256', 'declared_profiles'):
        if saved.get(key) != result[key]:
            raise ValueError('Profile checkpoint has changed inputs or implementation: ' + key)
    for name, profile in saved['profiles'].items():
        if name not in result['declared_profiles']:
            raise ValueError('Profile checkpoint contains an undeclared method.')
        if profile['state'] == 'complete':
            path = folder / (name + '.npz')
            if not path.exists() or digest(path) != profile.get('arrays_sha256'):
                raise ValueError('Profile checkpoint arrays changed: ' + name)
        elif profile['state'] not in ('failed', 'not_applicable'):
            raise ValueError('Profile checkpoint contains an unfinished method.')
    return saved['profiles']


def initialize(source, packages, output, profiles=None, prepared_inputs=False):
    global PROFILES, PREPARED_INPUTS, SOURCE_SHA256
    PREPARED_INPUTS = prepared_inputs
    SOURCE_SHA256 = source_digest(source / 'services/worker/app')
    if profiles is not None:
        PROFILES = profiles
    for key in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'NUMBA_NUM_THREADS'):
        os.environ[key] = '1'
    os.environ.update(EXOPLANET_WORLD_WORK_ROOT=str(output / 'runtime'), EXOPLANET_WORLD_DISCOVERY_BLS_BACKEND='cpu', MPLBACKEND='Agg')
    sys.path[:0] = [str(packages), str(source / 'services/worker')]
    os.nice(5)


def load_prepared_curves(folder, expected_tic, selected_sectors=None):
    """Read exact normalized photons, keeping their measured uncertainties."""
    import numpy as np
    input_file = folder / 'input-curves.npz'
    prior = json.loads((folder / 'input-curves.json').read_text())
    if prior['state'] not in {'prepared', 'prepared_partial'} or prior['tic'] != expected_tic or prior['partition'] != 'development':
        raise ValueError('Prepared development inputs are missing or belong to a different target.')
    if digest(input_file) != prior['arrays_sha256']:
        raise ValueError('Prepared photon artifact changed after validation.')
    with np.load(input_file, allow_pickle=False) as data:
        if data['columns'].tolist() != ['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector']:
            raise ValueError('Prepared photon columns are not the declared input schema.')
        rows = data['rows'].copy()
    if rows.ndim != 2 or rows.shape[1] != 5:
        raise ValueError('Prepared photon dimensions are invalid.')
    details = {int(p['metadata']['sector']): p['metadata'] for p in prior['inputs']}
    if set(np.unique(rows[:, 4])) != set(details):
        raise ValueError('Prepared sector metadata does not match its photons.')
    if selected_sectors is not None:
        selected = set(selected_sectors)
        if not selected or len(selected) != len(selected_sectors) or not selected <= set(details):
            raise ValueError('Selected study sectors must be unique, nonempty and present in the prepared photons.')
        rows = rows[np.isin(rows[:, 4], list(selected))]
    curves = [dict(time=rows[rows[:, 4] == s, 0], raw=rows[rows[:, 4] == s, 1],
                   flux=rows[rows[:, 4] == s, 2], error=rows[rows[:, 4] == s, 3],
                   sector=rows[rows[:, 4] == s, 4], metadata=details[int(s)]) for s in np.unique(rows[:, 4])]
    return curves, prior, input_file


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


def blind_sho_seed(case, result, time_values, original, sectors):
    """Reuse only blind proposals computed on these exact input photons.

    A pinned external result saves repeating the same quarter-day search. With
    new inputs, that profile must finish earlier in this run. Catalog timings,
    labels, and references are neither read nor used to choose masks.
    """
    import numpy as np
    from app.discovery.science import candidate_mask, credible_companion
    name = 'fixed-biweight-quarter-day'
    declared = case.get('blind_seed_result')
    if declared:
        path = Path(declared['path'])
        if digest(path) != declared['sha256']:
            raise ValueError('Blind seed result changed after declaration.')
        seed = json.loads(path.read_text())
        if (seed.get('tic') != case['tic'] or seed.get('partition') != 'development'
                or seed.get('state') != 'complete' or seed.get('input_sha256') != result['input_sha256']):
            raise ValueError('Blind seed result belongs to different input photons.')
        artifact = path.with_name(name + '.npz')
        if digest(artifact) != declared['arrays_sha256']:
            raise ValueError('Blind seed arrays changed after declaration.')
        with np.load(artifact, allow_pickle=False) as data:
            rows = data['rows']
            if (data['columns'].tolist() != ['time_btjd', 'raw_normalized', 'corrected_normalized',
                    'detrended_normalized', 'flux_error', 'sector', 'included_in_search']
                    or not all(np.array_equal(rows[:, i], expected)
                               for i, expected in ((0, time_values), (2, original), (5, sectors)))):
                raise ValueError('Blind seed arrays have different cadence identity.')
        origin = {'result_sha256': declared['sha256'], 'arrays_sha256': declared['arrays_sha256']}
    else:
        seed, origin = result, {'source': 'earlier blind profile in this run'}
    profile = seed.get('profiles', {}).get(name, {})
    if profile.get('state') != 'complete':
        raise ValueError('SHO needs a completed blind quarter-day profile on the same inputs.')
    candidates = [c for c in profile['candidates'] if credible_companion(c)]
    return candidate_mask(time_values, candidates), {
        **origin, 'profile': name, 'policy': 'SNR >=7 and at least2 measured events; unchanged native mask padding',
        'proposals': [{k: c[k] for k in ('rank', 'period_days', 'epoch_btjd', 'duration_hours', 'snr', 'transits')}
                      for c in candidates]}


def run_case(task):
    case, upstream, output = task
    import numpy as np
    import wotan
    from app.discovery import science, reports
    folder = output / 'cases' / case['tic']; folder.mkdir(parents=True, exist_ok=True)
    input_file = upstream / 'cases' / case['tic'] / 'original.npz'
    original_detrend = science.detrend
    result = {'tic': case['tic'], 'partition': 'development', 'profiles': {}, 'state': 'partial',
              'case_sha256': hashlib.sha256(json.dumps(case, sort_keys=True, allow_nan=False).encode()).hexdigest(),
              'harness_sha256': digest(__file__), 'source_sha256': SOURCE_SHA256 or source_digest(Path(science.__file__).parents[1]),
              'declared_profiles': PROFILES}
    try:
        if PREPARED_INPUTS:
            curves, prior, input_file = load_prepared_curves(
                upstream / 'cases' / case['tic'], case['tic'], case.get('study_sectors'))
            curves, coverage = science.bounded_combined_curves(curves, case['search_options'])
            t, original, errors, sectors = (np.concatenate([c[k] for c in curves]) for k in ('time', 'flux', 'error', 'sector'))
            order = np.argsort(t)
            t, original, errors, sectors = (a[order] for a in (t, original, errors, sectors))
            result['coverage_selection'] = coverage
            result['input_coverage'] = {'state': prior['state'], 'input_failures': prior.get('input_failures', []),
                                        'requested_sectors': [int(p['sequence_number']) for p in case['products']],
                                        'loaded_sectors': [int(p['metadata']['sector']) for p in prior['inputs']]}
            if case.get('study_sectors') is not None:
                result['input_coverage']['selected_study_sectors'] = list(case['study_sectors'])
        else:
            prior = json.loads(input_file.with_name('result.json').read_text())
            if prior.get('state') != 'complete':
                raise ValueError('Upstream first-pass case is incomplete or failed; do not replace its outcome.')
            with np.load(input_file, allow_pickle=False) as data:
                rows = data['rows'].copy()
            t, original, errors, sectors = rows[:, 0], rows[:, 2], rows[:, 4] * rows[:, 2] / rows[:, 3], rows[:, 5]
            details = {int(p['metadata']['sector']): p['metadata'] for p in prior['inputs']}
            curves = [dict(time=t[sectors == s], flux=original[sectors == s], raw=rows[sectors == s, 1],
                           error=errors[sectors == s], sector=sectors[sectors == s], metadata=details[int(s)]) for s in np.unique(sectors)]
        result.update(input_sha256=digest(input_file), original_products=prior['inputs'],
                      error_reconstruction=('Exact science.load_curve normalized uncertainties; no detrended-error reconstruction.' if PREPARED_INPUTS else
                          'Original error = saved detrended error * corrected flux / detrended flux; both comparison engines receive exactly these same arrays.'))
        result['profiles'] = resume_profiles(folder, result)
        for name, profile in PROFILES.items():
            if name in result['profiles']:
                continue
            options = {k: case['search_options'][k] for k in ('period_min', 'period_max', 'trend_days', 'mask_known')}
            if name != 'original':
                options.update(max_signals=6, continue_after_weak=True)
            options.update(profile['options'])
            diagnostics = None
            if profile['method'] == 'cosine-biweight':
                try:
                    rotation_trend, diagnostics = periodic_trend(t, original, sectors)
                except Exception as error:
                    result['profiles'][name] = {'state': 'failed', 'options': options, 'error': type(error).__name__ + ': ' + str(error)}
                    save(folder / 'checkpoint.json', reports.json_numbers(result))
                    continue
                if rotation_trend is None:
                    result['profiles'][name] = {'state': 'not_applicable', 'options': options, 'diagnostics': diagnostics}
                    save(folder / 'checkpoint.json', reports.json_numbers(result))
                    continue
            else:
                rotation_trend = np.ones(len(t))

            started = time.monotonic()
            try:
                if profile['method'] == 'sho':
                    from discovery_sho import sho_trend_model
                    seed_mask, diagnostics = blind_sho_seed(case, result, t, original, sectors)
                    published_trend, trend_diagnostics = sho_trend_model(t, errors, sectors, seed_mask)
                else:
                    published_trend, trend_diagnostics = published_trend_model(t, rotation_trend, refit=profile.get('refit_trend', True))
                science.detrend = original_detrend if profile['method'] == 'lightkurve' else published_trend
                found = science.enhanced_search(curves, {'signals': [], 'checks': []}, options, lambda *_: None)
                values = found.pop('csv_data')
                np.savez_compressed(folder / (name + '.npz'), rows=values, columns=found['columns'])
                result['profiles'][name] = {'state': 'complete', 'options': options, 'method': profile['method'],
                    'arrays_sha256': digest(folder / (name + '.npz')),
                    'periodic_trend_diagnostics': diagnostics, 'candidates': found['candidates'],
                    'trend_diagnostics': trend_diagnostics if profile['method'] != 'lightkurve' else None,
                    'policy': found['search_policy'], 'seconds': time.monotonic() - started}
            except Exception as error:
                result['profiles'][name] = {'state': 'failed', 'options': options, 'error': type(error).__name__ + ': ' + str(error)}
            save(folder / 'checkpoint.json', reports.json_numbers(result))
            print(json.dumps({'tic': case['tic'], 'profile': name, 'state': result['profiles'][name]['state'],
                              'seconds': round(time.monotonic() - started, 2)}), flush=True)
        result['state'] = 'complete'
    except Exception as error:
        result.update(state='failed', error=type(error).__name__ + ': ' + str(error))
    finally:
        science.detrend = original_detrend
    save(folder / 'result.json', reports.json_numbers(result))
    return {'tic': case['tic'], 'state': result['state']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ('manifest', 'upstream', 'source', 'packages', 'output'):
        parser.add_argument('--' + argument, type=Path, required=True)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--prepared-inputs', action='store_true',
                        help='Use separately staged input-curves artifacts, with explicit supplemental coverage bounds.')
    parser.add_argument('--profiles', nargs='+', choices=tuple(PROFILES),
                        help='Run only these declared profiles; omitted profiles are not recomputed.')
    args = parser.parse_args()
    if not 1 <= args.workers <= 7:
        parser.error('Use 1–7 workers.')
    if args.profiles and len(set(args.profiles)) != len(args.profiles):
        parser.error('Choose each profile only once.')
    profiles = {name: value for name, value in PROFILES.items()
                if (args.profiles is None and value['method'] != 'sho' and not value.get('opt_in', False))
                or (args.profiles is not None and name in args.profiles)}
    manifest = json.loads(args.manifest.read_text())
    if any(c.get('partition') != 'development' for c in manifest['cases']):
        parser.error('This diagnostic may use development hosts only.')
    args.output.mkdir(parents=True, exist_ok=True)
    import fcntl
    lock = (args.output / '.run.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    files = {str(p.relative_to(args.source)): digest(p) for p in sorted((args.source / 'services/worker/app').rglob('*.py'))}
    sys.path.insert(0, str(args.packages))
    settings = {'scope': __doc__, 'manifest_sha256': digest(args.manifest), 'source_files': files,
                'harness_sha256': digest(__file__), 'profiles': profiles, 'packages': str(args.packages),
                'prepared_inputs': args.prepared_inputs,
                'environment': {name: version(name) for name in ('numpy', 'scipy', 'astropy', 'lightkurve', 'wotan')}}
    if any(p['method'] == 'sho' for p in profiles.values()):
        settings['sho_module_sha256'] = digest(Path(__file__).with_name('discovery_sho.py'))
        settings['environment']['celerite2'] = version('celerite2')
    settings_file = args.output / 'settings.json'
    if settings_file.exists() and json.loads(settings_file.read_text()) != settings:
        parser.error('Frozen settings changed; do not overwrite a previous experiment.')
    save(settings_file, settings)
    done = {p.parent.name for p in (args.output / 'cases').glob('*/result.json')
            if json.loads(p.read_text()).get('state') in {'complete', 'failed'}}
    # Scheduling order only: the entire declared universe is preserved. Recovery,
    # candidate flags and scientific scores never choose which hosts are run.
    cases = sorted(manifest['cases'], key=lambda c: (0 if 'confirmed/known' in c['selection'] else 1, c['tic']))
    tasks = [(c, args.upstream, args.output) for c in cases if c['tic'] not in done]
    with mp.get_context('spawn').Pool(args.workers, initializer=initialize,
            initargs=(args.source, args.packages, args.output, profiles, args.prepared_inputs), maxtasksperchild=4) as pool:
        for result in pool.imap_unordered(run_case, tasks):
            print(json.dumps(result), flush=True)
    if files != {str(p.relative_to(args.source)): digest(p) for p in sorted((args.source / 'services/worker/app').rglob('*.py'))}:
        raise RuntimeError('Scientific source changed during the run.')


if __name__ == '__main__':
    main()
