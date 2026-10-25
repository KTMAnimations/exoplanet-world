#!/usr/bin/env python3
"""Extend execution time for unfinished frozen coverage chunks, without tuning.

The first pass must be terminal. Its protocol, source, completed seeds and
execution records remain unchanged. The frozen worker skips completed seeds;
partially evaluated seeds are recalculated, with their old evidence archived.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def load_runner(root):
    import json
    protocol = json.loads((root / 'protocol.json').read_text())
    path = Path(protocol['source']) / 'scripts/run-discovery-seeded-coverage.py'
    spec = importlib.util.spec_from_file_location('original_seeded_runner', path)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    runner.verify(root)
    return runner


def inventory(runner, root, protocol):
    cases = {case['key']: case for case in protocol['cases']}
    records, states = {}, Counter()
    for case in cases.values():
        runner.require(runner.read(root / 'cases' / case['key'] / 'input.json') == case,
                       'Changed frozen case.')
        folder = Path(case['prepared'])
        for name, key in [('input-curves.npz', 'input_sha256'), ('input-curves.json', 'metadata_sha256')]:
            runner.require(runner.digest(folder / name) == case[key], 'Changed frozen photons.')
        for number in range(len(case['seeds'])):
            path = root / 'cases' / case['key'] / f'seed-{number:03}.json'
            saved = runner.saved_seed(path, case, number)
            state = saved['state'] if saved is not None else 'unvisited'
            runner.require(state in ('complete', 'running', 'failed', 'unvisited'), 'Unknown seed state.')
            states[state] += 1
            records[str(path.relative_to(root))] = {
                'state': state, 'sha256': runner.digest(path) if saved is not None else None}
    pending = [number for number, task in enumerate(protocol['tasks']) if any(
        records[f"cases/{task['case']}/seed-{n:03}.json"]['state'] != 'complete' for n in task['seeds'])]
    return records, dict(states), pending


def launch(runner, root, attempt, task, seconds, lock_fd):
    prefix = attempt / 'tasks' / f'{task:05}'
    prefix.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    for key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS',
                'MKL_NUM_THREADS', 'NUMBA_NUM_THREADS'):
        env[key] = '1'
    started = time.monotonic()
    with prefix.with_suffix('.log').open('w') as log:
        # A surviving child keeps the same exclusion lock if its coordinator
        # disappears, preventing a second writer from racing its checkpoints.
        child = subprocess.Popen([sys.executable, runner.__file__, 'worker', '--output', str(root),
                                  '--task', str(task)], env=env, stdout=log, stderr=subprocess.STDOUT,
                                 start_new_session=True, pass_fds=(lock_fd,))
        runner.save(prefix.with_suffix('.process.json'), {'pid': child.pid, 'started_at': time.time()})
        try:
            code = child.wait(timeout=seconds)
            state = 'terminal' if code == 0 else 'failed'
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()
            code, state = child.returncode, 'timeout_unresolved'
    result = {'task': task, 'state': state, 'exit_code': code, 'seconds': time.monotonic() - started}
    runner.save(prefix.with_suffix('.json'), result)
    return result


def run(root, attempt, seconds=1200, workers=4):
    root, attempt = root.resolve(), attempt.resolve()
    with (root / '.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('The frozen run or another recovery is still active.') from error
        runner = load_runner(root)
        protocol = runner.verify(root)
        runner.require(isinstance(seconds, int) and protocol['chunk_seconds'] < seconds <= 3600,
                       'Recovery must extend the chunk limit, up to 3600 seconds.')
        runner.require(isinstance(workers, int) and 1 <= workers <= protocol['workers'],
                       'Recovery may not increase frozen concurrency.')
        status = runner.read(root / 'status.json')
        runner.require(status['state'] == 'terminal' and (root / 'complete.json').exists(),
                       'First-pass execution is not terminal under this protocol.')
        complete = runner.read(root / 'complete.json')
        runner.require(status['state'] == complete['state'] == 'terminal'
                       and complete['protocol_sha256'] == runner.digest(root / 'protocol.json'),
                       'First-pass execution is not terminal under this protocol.')
        results = complete['results']
        runner.require(len(results) == len(protocol['tasks'])
                       and {r['task'] for r in results} == set(range(len(protocol['tasks']))),
                       'First-pass task coverage is incomplete.')
        for result in results:
            original = protocol['tasks'][result['task']]
            runner.require(all(result[k] == original[k] for k in ('case', 'seeds'))
                           and result['state'] in ('terminal', 'failed', 'timeout_unresolved'),
                           'First-pass task identity changed.')
        before, counts, unresolved = inventory(runner, root, protocol)
        # Extra wall time cannot resolve a recorded scientific exception (for
        # example a fixed period-grid limit). Do not relaunch failed-only chunks.
        pending = [task for task in unresolved if any(
            before[f"cases/{protocol['tasks'][task]['case']}/seed-{n:03}.json"]['state']
            in ('running', 'unvisited') for n in protocol['tasks'][task]['seeds'])]
        protected = {name: runner.digest(root / name) for name in ('protocol.json', 'complete.json', 'status.json')}
        amendment = {
            'scope': __doc__, 'script_sha256': runner.digest(Path(__file__)),
            'root': str(root), 'protected_first_pass': protected, 'started_at': time.time(),
            'chunk_seconds': seconds, 'workers': workers, 'selected_tasks': pending,
            'selection': 'Every task with running or unvisited seeds, using execution state only; no reference labels or scores. Failed-only tasks remain unresolved.',
            'unresolved_tasks_before': unresolved,
            'before': before, 'before_counts': counts}
        attempt.mkdir(parents=True, exist_ok=False)
        for name, item in before.items():
            if item['sha256'] is not None and item['state'] != 'complete':
                backup = attempt / 'prior' / name
                backup.parent.mkdir(parents=True, exist_ok=True)
                backup.write_bytes((root / name).read_bytes())
        runner.save(attempt / 'amendment.json', amendment)
        runner.save(attempt / 'process.json', {'pid': os.getpid(), 'started_at': amendment['started_at']})
        done = []
        def report(state):
            runner.save(attempt / 'status.json', {'state': state, 'finished': len(done), 'total': len(pending),
                        'counts': dict(Counter(result['state'] for result in done))})
        report('running')
        with ThreadPoolExecutor(max_workers=workers) as pool:
            jobs = [pool.submit(launch, runner, root, attempt, task, seconds, lock.fileno()) for task in pending]
            for future in as_completed(jobs):
                done.append(future.result())
                report('running')
        runner.verify(root)
        after, after_counts, remaining = inventory(runner, root, protocol)
        runner.require(all(runner.digest(root / name) == sha for name, sha in protected.items()),
                       'First-pass execution records changed.')
        runner.require(all(after[name] == item for name, item in before.items() if item['state'] == 'complete'),
                       'A completed first-pass seed was changed.')
        receipt = {'state': 'terminal', 'finished_at': time.time(),
                   'amendment_sha256': runner.digest(attempt / 'amendment.json'),
                   'results': done, 'after': after, 'after_counts': after_counts,
                   'remaining_tasks': remaining, 'all_declared_seeds_complete': not remaining}
        runner.save(attempt / 'complete.json', receipt)
        report('terminal')
        return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--attempt', type=Path, required=True)
    parser.add_argument('--chunk-seconds', type=int, default=1200)
    parser.add_argument('--workers', type=int, default=4)
    args = parser.parse_args()
    result = run(args.run, args.attempt, args.chunk_seconds, args.workers)
    import json
    print(json.dumps({k: result[k] for k in ('state', 'after_counts', 'remaining_tasks', 'all_declared_seeds_complete')}))
