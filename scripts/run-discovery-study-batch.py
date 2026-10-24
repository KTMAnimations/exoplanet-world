#!/usr/bin/env python3
"""Run a frozen, development-only comparison plan with bounded concurrency.

Each child uses the existing study's exact input checks and method checkpoints.
Candidate recovery fits run only after blind searches finish. Their reference
manifest never enters a search command. This is not a production science policy.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text())


def save(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('plan', 'source', 'packages', 'gp-packages', 'references'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--workers', type=int, choices=range(1, 7), default=3)
    args = parser.parse_args()
    import fcntl
    lock = args.plan.with_suffix('.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    tasks = read(args.plan)['tasks']
    assert len({t['name'] for t in tasks}) == len(tasks)
    assert len({str(Path(t['output']).resolve()) for t in tasks}) == len(tasks), 'Tasks must have separate output directories.'
    for task in tasks:
        manifest = Path(task['manifest'])
        assert digest(manifest) == task['manifest_sha256']
        for case in read(manifest)['cases']:
            assert case['partition'] == 'development' and not case['search_options']['mask_known']
            assert 'references' not in case and 'original_candidates' not in case, 'Search manifests must omit scoring labels.'
            prepared = read(Path(task['upstream']) / 'cases' / case['tic'] / 'input-curves.json')
            assert prepared['state'] in ('prepared', 'prepared_partial'), 'Inputs must be prepared before starting a batch.'
    harness = args.source / 'study-discovery-published-baseline.py'
    refiner = Path(__file__).with_name('refine-discovery-recovery.py')
    implementation = [Path(__file__), harness, refiner, refiner.with_name('discovery_refinement_bounds.py')]
    settings = {'plan_sha256': digest(args.plan), 'references_sha256': digest(args.references),
                'implementation_sha256': {str(p): digest(p) for p in implementation},
                'source_sha256': {str(p.relative_to(args.source)): digest(p)
                                  for p in sorted((args.source / 'services/worker/app').rglob('*.py'))},
                'scope': __doc__}
    path = args.plan.with_name('batch-settings.json')
    if path.exists():
        assert read(path) == settings, 'Frozen batch inputs changed.'
    else:
        save(path, settings)
    env = {**os.environ, 'PYTHONPATH': os.pathsep.join(map(str, (args.source, args.gp_packages)))}
    for key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'MKL_NUM_THREADS', 'NUMBA_NUM_THREADS'):
        env[key] = '1'

    def run(task):
        output = Path(task['output'])
        output.mkdir(parents=True, exist_ok=True)
        commands = [
            [sys.executable, '-u', str(harness), '--manifest', task['manifest'], '--source', str(args.source),
             '--packages', str(args.packages), '--output', str(output), '--upstream', task['upstream'],
             '--workers', '1', '--prepared-inputs', '--profiles', *task['profiles']],
            [sys.executable, '-u', str(refiner), '--study', str(output), '--source', str(args.source),
             '--references', str(args.references)],
        ]
        started = time.monotonic()
        with (output / 'batch.log').open('ab') as log:
            for command in commands:
                result = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT)
                if result.returncode:
                    return {'name': task['name'], 'state': 'failed', 'exit_code': result.returncode,
                            'stage': 'search' if command == commands[0] else 'refinement'}
        return {'name': task['name'], 'state': 'complete', 'seconds': time.monotonic() - started}

    started, completed = time.time(), []
    status = args.plan.with_name('batch-status.json')
    save(status, {'state': 'running', 'started_at': started, 'total': len(tasks), 'workers': args.workers})
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run, task): task for task in tasks}
        for future in as_completed(futures):
            try:
                value = future.result()
            except Exception as error:
                value = {'name': futures[future]['name'], 'state': 'failed',
                         'error': type(error).__name__ + ': ' + str(error)}
            completed.append(value)
            save(status, {'state': 'running', 'started_at': started, 'total': len(tasks), 'completed': completed})
            print(json.dumps(value), flush=True)
    assert settings['implementation_sha256'] == {str(p): digest(p) for p in implementation}
    assert settings['source_sha256'] == {str(p.relative_to(args.source)): digest(p)
                                       for p in sorted((args.source / 'services/worker/app').rglob('*.py'))}
    assert settings['plan_sha256'] == digest(args.plan), 'Batch plan changed during execution.'
    assert settings['references_sha256'] == digest(args.references), 'Scoring references changed during execution.'
    assert all(digest(Path(task['manifest'])) == task['manifest_sha256'] for task in tasks), 'A search manifest changed during execution.'
    success = all(t['state'] == 'complete' for t in completed)
    save(status, {'state': 'complete' if success else 'failed', 'started_at': started,
                  'finished_at': time.time(), 'total': len(tasks), 'completed': completed})
    return 0 if success else 1


if __name__ == '__main__':
    sys.exit(main())
