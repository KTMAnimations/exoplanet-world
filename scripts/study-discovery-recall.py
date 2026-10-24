#!/usr/bin/env python3
"""Development-only, paired diagnosis of missed blind TESS transit searches.

The published ephemerides are used for scoring and explicitly labelled oracle
diagnostics only. They never enter a search or its trend mask. Preserve the
original strict period/epoch endpoint; this is not a sealed performance test.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import sys
import time

PROFILES = {
    'original': {},
    'continue-six': {'max_signals': 6, 'continue_after_weak': True},
    'robust-two-day': {'max_signals': 6, 'continue_after_weak': True, 'trend_sigma': 3., 'trend_iterations': 3},
    'robust-one-day': {'max_signals': 6, 'continue_after_weak': True, 'trend_sigma': 3., 'trend_iterations': 3, 'trend_days': 1.},
    'robust-half-day': {'max_signals': 6, 'continue_after_weak': True, 'trend_sigma': 3., 'trend_iterations': 3, 'trend_days': .5},
}


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')


def read_rows(path, partition=None):
    # Benchmark JSONL uses the canonical json.dumps serialization. Filter its
    # partition marker before deserializing any scientific outcomes.
    marker = ('"partition": ' + json.dumps(partition)).encode() if partition else None
    with Path(path).open('rb') as stream:
        for line in stream:
            if line.endswith(b'\n') and (marker is None or marker in line):
                yield json.loads(line)


def strict_match(candidate, truth):
    p, e, d = (truth.get(k) for k in ('pl_orbper', 'pl_tranmid', 'pl_trandurh'))
    if not p or e is None or not d:
        return False
    error = abs((candidate['epoch_btjd'] - (e - 2457000) + p / 2) % p - p / 2)
    return abs(candidate['period_days'] / p - 1) <= .001 and error <= d / 24


def prepare(root, output):
    misses = json.loads((root / 'recall-diagnosis/development-misses.json').read_text())
    selected = {}
    for reason in sorted({r['reason'] for r in misses}):
        hosts = {r['tic']: r for r in misses if r['reason'] == reason}
        ordered = sorted(hosts, key=lambda tic: hashlib.sha256(('recall-pilot-v1|' + tic).encode()).hexdigest())
        for tic in ordered[:2]:
            selected[tic] = 'miss: ' + reason
    records = {}
    regression, false = [], []
    for record in read_rows(root / 'baseline-single-sector.jsonl', 'development'):
        if record.get('partition') != 'development' or record.get('state') != 'complete':
            continue
        if record['tic'] in selected:
            records[record['tic']] = record
        scores = record.get('scores', [])
        if any(s.get('recovered') and s.get('disposition') in {'CP', 'KP'} for s in scores):
            regression.append(record)
        if any(s.get('recovered') and s.get('disposition') in {'FP', 'FA'} for s in scores):
            false.append(record)
    for label, rows in [('recovered regression', regression), ('catalogued false signal', false)]:
        rows.sort(key=lambda r: hashlib.sha256(('recall-control-v1|' + r['tic']).encode()).hexdigest())
        count = 0
        for record in rows:
            if record['tic'] in selected:
                continue
            selected[record['tic']] = label; records[record['tic']] = record
            count += 1
            if count == 4:
                break
    controls = [r for r in read_rows(root / 'controls-baseline.jsonl', 'development')
                if r.get('partition') == 'development' and r.get('state') == 'complete']
    controls.sort(key=lambda r: hashlib.sha256(('recall-background-v1|' + r['tic']).encode()).hexdigest())
    for record in controls[:2]:
        selected[record['tic']] = 'TOI-unreported background; not an adjudicated negative'
        records[record['tic']] = record
    if selected.keys() != records.keys():
        raise ValueError('A selected development host is missing its original complete record.')
    cases = []
    for tic in selected:
        r = records[tic]
        cases.append({k: r.get(k) for k in ('tic', 'partition', 'references', 'products', 'inputs', 'star', 'selected_sectors', 'search_options', 'scores')}
                     | {'selection': selected[tic], 'original_candidates': [compact(c) for c in r.get('candidates', [])]})
    write(output, {'scope': 'Selected development failures and regression controls; no independent accuracy claim.',
                   'profiles': PROFILES, 'cases': cases})
    print(json.dumps({'cases': len(cases), 'selections': {c['tic']: c['selection'] for c in cases}}), flush=True)


def compact(candidate):
    keys = ('rank', 'period_days', 'epoch_btjd', 'duration_hours', 'snr', 'search_snr', 'depth_ppm', 'depth_error_ppm',
            'transits', 'flags', 'search_attempt', 'events', 'duplicate_peaks', 'companion_mask_ranks')
    return {k: candidate[k] for k in keys if k in candidate}


def initialize(source, output):
    for key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'NUMEXPR_NUM_THREADS'):
        os.environ[key] = '1'
    os.environ['MPLBACKEND'] = 'Agg'
    os.environ['EXOPLANET_WORLD_WORK_ROOT'] = str(output / 'runtime')
    sys.path.insert(0, str(source / 'services/worker'))
    if hasattr(os, 'nice'):
        os.nice(5)


def run_case(task):
    case, output, backend = task
    import numpy as np
    from app.discovery import archive, science, bls_metal
    begin = time.monotonic()
    directory = output / 'cases' / case['tic']; directory.mkdir(parents=True, exist_ok=True)
    curves, inputs = [], []
    try:
        for item in case['inputs']:
            path = Path(item['path'])
            if not path.exists():
                path = archive.download_product(item['product'])
            if digest(path) != item['sha256']:
                raise ValueError('Public input bytes differ from the frozen baseline.')
            curve = science.load_curve(path, item['product'], case['tic'])
            curves.append(curve); inputs.append({'product': item['product'], 'sha256': item['sha256'], 'metadata': curve['metadata']})
        os.environ['EXOPLANET_WORLD_DISCOVERY_BLS_BACKEND'] = backend
        result = {'tic': case['tic'], 'selection': case['selection'], 'inputs': inputs, 'profiles': {}}
        # Truth is deliberately absent from both known objects and the search
        # options; oracle measurements below run only after the blind search.
        known = {'signals': [], 'checks': [{'source': 'Blind development experiment', 'status': 'checked'}]}
        for name, changes in PROFILES.items():
            options = {k: case['search_options'][k] for k in ('period_min', 'period_max', 'trend_days', 'mask_known')}
            options.update(changes)
            started = time.monotonic(); bls_metal.diagnostics(reset=True)
            found = science.enhanced_search(curves, known, options, lambda *_: None)
            rows = np.asarray(found.pop('csv_data'), dtype=float)
            np.savez_compressed(directory / (name + '.npz'), rows=rows, columns=found['columns'])
            candidates = [compact(c) for c in found['candidates']]
            oracle = []
            for truth in case.get('references') or []:
                if not all(truth.get(k) for k in ('pl_orbper', 'pl_tranmid', 'pl_trandurh')):
                    continue
                diagnostic = science.vet_signal(rows[:, 0], rows[:, 3], rows[:, 4], rows[:, 5],
                    truth['pl_orbper'], truth['pl_tranmid'] - 2457000, truth['pl_trandurh'] / 24, known)
                oracle.append({'toi': truth['toi'], 'disposition': truth.get('tfopwg_disp'),
                               'strict_match': any(strict_match(c, truth) for c in candidates),
                               'published_ephemeris_diagnostic_only': compact(diagnostic)})
            result['profiles'][name] = {'options': options, 'candidates': candidates, 'oracle_diagnostics': oracle,
                 'seconds': time.monotonic() - started, 'gpu': bls_metal.diagnostics(), 'policy': found['search_policy'],
                 'cadences': found['cadences'], 'trial_periods': found['trial_periods']}
            write(directory / 'result.json', result)
            print(json.dumps({'tic': case['tic'], 'profile': name, 'seconds': round(time.monotonic()-started,2),
                              'strict_matches': [o['toi'] for o in oracle if o['strict_match']]}), flush=True)
        result.update(state='complete', seconds=time.monotonic() - begin)
    except Exception as error:
        result = {'tic': case['tic'], 'state': 'failed', 'error': type(error).__name__ + ': ' + str(error), 'seconds': time.monotonic()-begin}
    write(directory / 'result.json', result)
    return result


def run(args):
    manifest = json.loads(args.manifest.read_text())
    if manifest['profiles'] != PROFILES:
        raise ValueError('Declared profile settings changed.')
    files = {str(p.relative_to(args.source)): digest(p) for p in sorted((args.source / 'services/worker/app').rglob('*.py'))}
    args.output.mkdir(parents=True, exist_ok=True)
    settings = {'source_files': files, 'manifest_sha256': digest(args.manifest), 'harness_sha256': digest(__file__), 'backend': args.backend}
    settings_path = args.output / 'settings.json'
    if settings_path.exists() and json.loads(settings_path.read_text()) != settings:
        raise ValueError('Existing experiment has different source, manifest, harness or backend.')
    write(settings_path, settings)
    done = {p.parent.name for p in (args.output / 'cases').glob('*/result.json') if json.loads(p.read_text()).get('state') == 'complete'}
    tasks = [(c, args.output, args.backend) for c in manifest['cases'] if c['tic'] not in done]
    with mp.get_context('spawn').Pool(args.workers, initializer=initialize, initargs=(args.source, args.output), maxtasksperchild=2) as pool:
        for result in pool.imap_unordered(run_case, tasks, chunksize=1):
            print(json.dumps({'tic': result['tic'], 'state': result['state'], 'seconds': result['seconds'], 'error': result.get('error')}), flush=True)
    if files != {str(p.relative_to(args.source)): digest(p) for p in sorted((args.source / 'services/worker/app').rglob('*.py'))}:
        raise ValueError('Scientific source changed while running.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    p = commands.add_parser('prepare'); p.add_argument('--root', type=Path, required=True); p.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('run'); p.add_argument('--manifest', type=Path, required=True); p.add_argument('--source', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True); p.add_argument('--workers', type=int, default=2); p.add_argument('--backend', choices=['cpu', 'metal', 'auto'], default='cpu')
    args = parser.parse_args()
    if args.command == 'prepare':
        prepare(args.root, args.output)
    else:
        if not 1 <= args.workers <= 7:
            parser.error('Use 1–7 workers.')
        run(args)


if __name__ == '__main__':
    main()
