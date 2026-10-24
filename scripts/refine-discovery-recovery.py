#!/usr/bin/env python3
"""Bounded development recovery refinement after a completed blind search.

Catalog periods only select work whose mathematical bounds can change recovery.
They never initialize fits or choose their bounds. This cannot estimate general
false-alert rates or replace fitting for scientific parameter estimation.
"""
import argparse
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys
import time

from discovery_refinement_bounds import possible_period_recovery

# Updating the fit implementation requires rechecking its parameterization and
# the retrospective bound validation before accepting a new fingerprint.
JOINT_SHA256 = '5d1188a89e41042308888f498d0bcbb6b2e427731d65a157c4888b1b3c29117f'


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def fit_profile(data, candidates, selected_rank=None):
    """Same photometry, masks, bins, exposure model and bounds as v1 refinement."""
    import numpy as np
    from app.discovery.science import bin_series, candidate_mask
    from app.discovery.joint import fit_peak
    fits = []
    for c in candidates:
        if selected_rank is not None and c['rank'] != selected_rank:
            continue
        if c.get('snr') is None or c['snr'] < 4 or c['transits'] < 2:
            continue
        clean = (data[:, 6] > 0) & ~candidate_mask(data[:, 0], candidates, exclude_rank=c['rank'])
        rows, exposures = [], {}
        for sector in np.unique(data[:, 5]):
            m = clean & (data[:, 5] == sector)
            if m.sum() < 50:
                continue
            t, f, e = bin_series(data[m, 0], data[m, 3], data[m, 4])
            rows.append((t, f, e, np.full(len(t), sector)))
            times = data[data[:, 5] == sector, 0]
            exposures[int(sector)] = max(5 / 1440, float(np.median(np.diff(times))))
        if not rows:
            continue
        t, f, e, s = [np.concatenate([r[i] for r in rows]) for i in range(4)]
        order = np.argsort(t)
        t, f, e, s = [a[order] for a in (t, f, e, s)]
        p, d = c['period_days'], c['duration_hours'] / 24
        half = d / max(1, np.ptp(t) / p)
        peak = {'period': p, 'duration': d, 'transit_time': c['epoch_btjd'],
                'depth': max(1e-7, c['depth_ppm'] / 1e6), 'edge': False,
                'period_min': p - half, 'period_max': p + half}
        started = time.monotonic()
        try:
            fit = fit_peak(t, f, e, s, peak, exposures)
        except Exception as error:
            fit = {'error': type(error).__name__ + ': ' + str(error)}
        fits.append({'original_rank': c['rank'], 'original_period': p,
                     'fit': fit, 'seconds': time.monotonic() - started})
    return fits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('study', 'source', 'references'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    # Set these before NumPy/SciPy import, including standalone invocations.
    for key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'MKL_NUM_THREADS'):
        os.environ[key] = '1'
    sys.path.insert(0, str(args.source / 'services/worker'))
    import numpy as np
    import fcntl
    native = args.source / 'services/worker/app/discovery/joint.py'
    assert digest(native) == JOINT_SHA256, 'Native fitting bounds changed; revalidate before skipping work.'
    sources = {str(p.relative_to(args.source)): digest(p)
               for p in sorted((args.source / 'services/worker/app').rglob('*.py'))}
    manifest = read(args.references)
    assert all(c['partition'] == 'development' for c in manifest['cases'])
    cases = {c['tic']: c for c in manifest['cases']}
    selected = {(m['tic'], m['toi']) for m in manifest['selected_misses']}
    lock = (args.study / '.recovery-refinement.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    for folder in sorted((args.study / 'cases').iterdir()):
        if not (folder / 'result.json').exists():
            continue
        tic = folder.name
        references = [r for r in cases[tic]['references'] if (tic, r['toi']) in selected]
        assert references, 'No declared development scoring references for this case.'
        raw = read(folder / 'result.json')
        assert raw['state'] == 'complete' and raw['partition'] == 'development' and raw['tic'] == tic
        identity = {'input_result_sha256': digest(folder / 'result.json'),
                    'references_sha256': digest(args.references), 'joint_sha256': JOINT_SHA256,
                    'source_sha256': hashlib.sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest(),
                    'environment': {name: version(name) for name in ('numpy', 'scipy', 'astropy')},
                    'script_sha256': digest(__file__), 'bound_helper_sha256': digest(Path(__file__).with_name('discovery_refinement_bounds.py'))}
        path = folder / 'recovery-refinement-v1.json'
        if path.exists():
            previous = read(path)
            assert previous['identity'] == identity, 'Frozen refinement inputs changed.'
            if previous['state'] == 'complete':
                for name, profile in raw['profiles'].items():
                    if profile['state'] == 'complete':
                        assert digest(folder / (name + '.npz')) == profile['arrays_sha256'] == previous['input_arrays_sha256'][name], 'Photons changed after refinement.'
                print(json.dumps({'tic': tic, 'state': 'reused'}), flush=True)
                continue
        else:
            previous = {'tic': tic, 'partition': 'development', 'state': 'partial',
                        'identity': identity, 'input_result_sha256': identity['input_result_sha256'],
                        'scope': __doc__, 'reference_tois': [r['toi'] for r in references],
                        'profiles': {}, 'skipped': {}, 'input_arrays_sha256': {}}
        for name, profile in raw['profiles'].items():
            if profile['state'] != 'complete':
                continue
            artifact = folder / (name + '.npz')
            actual = digest(artifact)
            assert actual == profile['arrays_sha256'], 'Photons changed after blind search.'
            if name in previous['input_arrays_sha256']:
                assert previous['input_arrays_sha256'][name] == actual
            previous['input_arrays_sha256'][name] = actual
            previous['profiles'].setdefault(name, [])
            previous['skipped'].setdefault(name, [])
            completed = {c['original_rank'] for c in previous['profiles'][name]} | {c['rank'] for c in previous['skipped'][name]}
            data = None
            for candidate in profile['candidates']:
                if candidate['rank'] in completed:
                    continue
                if not possible_period_recovery(candidate, references):
                    previous['skipped'][name].append({'rank': candidate['rank'], 'period_days': candidate['period_days'],
                        'duration_hours': candidate['duration_hours'], 'reason': 'Every allowed fitted period is outside every declared reference tolerance.'})
                else:
                    if data is None:
                        with np.load(artifact, allow_pickle=False) as stored:
                            data = stored['rows'].copy()
                    # The complete blind candidate list controls companion masks;
                    # no reference period/epoch is supplied to fit_profile.
                    fitted = fit_profile(data, profile['candidates'], selected_rank=candidate['rank'])
                    previous['profiles'][name].extend(fitted)
                    if not fitted:
                        previous['skipped'][name].append({'rank': candidate['rank'], 'reason': 'Existing native fit eligibility or cadence requirements not met.'})
                save(path, previous)
            assert digest(artifact) == actual
        assert digest(folder / 'result.json') == identity['input_result_sha256']
        previous['state'] = 'complete'
        save(path, previous)
        print(json.dumps({'tic': tic, 'state': 'complete', 'fits': sum(map(len, previous['profiles'].values())),
                          'skipped': sum(map(len, previous['skipped'].values()))}), flush=True)
    assert sources == {str(p.relative_to(args.source)): digest(p)
                       for p in sorted((args.source / 'services/worker/app').rglob('*.py'))}


if __name__ == '__main__':
    main()
