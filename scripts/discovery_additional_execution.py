"""Bounded native workers for the fixed supplementary campaign schedule."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import hashlib
from importlib.metadata import version, PackageNotFoundError
import json
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time


def read(path):
    return json.loads(Path(path).read_text())


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temp.replace(path)


def check_frozen(manifest_path, source, output):
    settings = read(output / 'settings.json')
    if (digest(manifest_path) != settings['manifest_sha256']
            or digest(__file__) != settings['additional_runner_sha256']
            or digest(source / 'scripts/run-discovery-pipeline.py') != settings['script_sha256']):
        raise ValueError('Frozen pipeline instructions changed.')
    current = {str(p.relative_to(source)): digest(p)
               for p in sorted((source / 'services/worker/app').rglob('*.py'))}
    if current != settings['source'] or settings['python'] != sys.version:
        raise ValueError('Frozen scientific implementation changed.')
    for package, expected in settings['dependencies'].items():
        try:
            actual = version(package)
        except PackageNotFoundError:
            actual = 'absent'
        if actual != expected:
            raise ValueError('Frozen scientific dependency changed: ' + package)
    manifest = read(manifest_path)
    for item in manifest['extractions']:
        folder = Path(item['prepared'])
        expected = settings['inputs'][item['name']]
        if (digest(folder / 'input-curves.npz') != expected['arrays_sha256']
                or digest(folder / 'input-curves.json') != expected['metadata_sha256']):
            raise ValueError('Frozen native photons changed.')
    return manifest


def saved(path, task, binding):
    if not path.exists():
        return None
    from app.discovery.additional_pipeline import identity
    value = read(path)
    if (identity(value['payload']) != value['sha256'] or value['payload']['task'] != task
            or value['payload']['binding'] != binding):
        raise ValueError('Published additional view changed.')
    return value['payload']


def publish(path, payload):
    from app.discovery.additional_pipeline import identity
    from app.discovery.reports import json_numbers
    value = json_numbers(payload)
    save(path, {'payload': value, 'sha256': identity(value)})


def worker(manifest_path, source, output, task_id, expected_plan):
    import numpy as np
    from app.discovery.additional_pipeline import execute
    manifest = check_frozen(manifest_path, source, output)
    plan_path = output / 'additional-plan.json'
    if digest(plan_path) != expected_plan:
        raise ValueError('Frozen additional schedule changed.')
    plan = read(plan_path)
    if digest(output / 'index.json') != plan['initial_index_sha256']:
        raise ValueError('Original search evidence changed.')
    task, = [t for t in plan['tasks'] if t['id'] == task_id]
    binding = {'plan_sha256': expected_plan, 'settings_sha256': digest(output / 'settings.json')}
    path = output / 'additional' / (task_id + '.json')
    entry = {'task': task, 'binding': binding, 'state': 'running'}
    started = time.monotonic()
    def checkpoint(value):
        entry.update(result=value, seconds=time.monotonic() - started)
        publish(path, entry)
    try:
        item, = [i for i in manifest['extractions'] if i['name'] == task['extraction']]
        with np.load(Path(item['prepared']) / 'input-curves.npz', allow_pickle=False) as packed:
            rows = packed['rows']
        curves = []
        for sector in task['sectors']:
            use = rows[:, 4] == sector
            curves.append(dict(time=rows[use, 0], raw=rows[use, 1], flux=rows[use, 2],
                               error=rows[use, 3], sector=rows[use, 4]))
        checkpoint({})
        result = execute(task, {task['extraction']: curves},
            {'tic': manifest['tic'], 'star': manifest.get('star', {}),
             'stellar_source': manifest.get('stellar_source', 'MAST TIC')}, checkpoint=checkpoint)
        entry['state'] = result['state']
        checkpoint(result)
    except Exception as error:
        entry.update(state='failed', error=type(error).__name__ + ': ' + str(error))
        checkpoint(entry.get('result', {}))
        raise


def run(manifest_path, source, output, extractions, records, options, *, seconds=60., workers=2):
    from app.discovery.additional_pipeline import plan, unresolved_mask
    planned = {**plan(extractions, records, options), 'initial_index_sha256': digest(output / 'index.json')}
    plan_path = output / 'additional-plan.json'
    if plan_path.exists() and read(plan_path) != planned:
        raise ValueError('Frozen supplementary plan changed.')
    if not plan_path.exists():
        save(plan_path, planned)
    binding = {'plan_sha256': digest(plan_path), 'settings_sha256': digest(output / 'settings.json')}
    manifest = check_frozen(manifest_path, source, output)
    context = {'tic': manifest.get('tic'), 'star': manifest.get('star', {}),
               'stellar_source': manifest.get('stellar_source', 'MAST TIC')}
    terminal = {'complete', 'insufficient_unblended_coverage', 'failed', 'timeout_unresolved'}
    active, outcomes = set(), {}
    guard = threading.Lock()
    stopped = threading.Event()
    started = time.monotonic()
    def launch(task):
        path = output / 'additional' / (task['id'] + '.json')
        old = saved(path, task, binding)
        if old and old['state'] in terminal:
            return old
        if stopped.is_set():
            raise InterruptedError('Additional execution interrupted.')
        unresolved = unresolved_mask(task, extractions, context)
        if unresolved is not None:
            value = {'task': task, 'binding': binding, 'state': unresolved['state'],
                     'result': unresolved, 'execution': 'identical native mask preflight; no period search required'}
            publish(path, value)
            return value
        command = [sys.executable, str(source / 'scripts/run-discovery-pipeline.py'),
                   '--manifest', str(manifest_path), '--source', str(source), '--output', str(output),
                   '--additional-task', task['id'], '--additional-plan-sha', binding['plan_sha256']]
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix('.log').open('a') as log:
            with guard:
                if stopped.is_set():
                    raise InterruptedError('Additional execution interrupted.')
                child = subprocess.Popen(command, stdout=log, stderr=log)
                active.add(child)
            timeout = False
            try:
                child.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                timeout = True
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait()
                with guard:
                    active.discard(child)
        value = saved(path, task, binding) or {'task': task, 'binding': binding}
        if stopped.is_set() and value.get('state') not in terminal:
            value.update(state='interrupted', worker_exit_code=child.returncode)
            publish(path, value)
        elif timeout:
            value.update(state='timeout_unresolved', wall_limit_seconds=seconds)
            publish(path, value)
        elif child.returncode != 0 and value.get('state') != 'failed':
            value.update(state='failed', error='Worker exit ' + str(child.returncode))
            publish(path, value)
        elif value.get('state') not in terminal:
            raise ValueError('Worker exited without a terminal checkpoint.')
        return value
    def status(state):
        result = {'state': state, 'total': len(planned['tasks']), 'finished': len(outcomes),
                  'counts': {s: sum(v['state'] == s for v in outcomes.values()) for s in sorted(terminal)},
                  'unvisited': len(planned['tasks']) - len(outcomes),
                  'seconds': time.monotonic() - started, **binding}
        save(output / 'additional-status.json', result)
        return result
    previous_handler = signal.getsignal(signal.SIGTERM)
    def interrupted(*_):
        raise KeyboardInterrupt('Additional execution interrupted.')
    signal.signal(signal.SIGTERM, interrupted)
    pool = ThreadPoolExecutor(max_workers=workers)
    pending = {}
    iterator = iter(planned['tasks'])
    try:
        status('running')
        def submit():
            task = next(iterator, None)
            if task is not None:
                pending[pool.submit(launch, task)] = task['id']
        for _ in range(workers):
            submit()
        while pending:
            completed, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in completed:
                key = pending.pop(future)
                outcomes[key] = future.result()
                progress = status('running')
                print(json.dumps({'additional_finished': progress['finished'], 'total': progress['total'],
                                  'state': outcomes[key]['state']}), flush=True)
                submit()
        check_frozen(manifest_path, source, output)
        result = status('terminal')
        result['artifacts'] = {key: digest(output / 'additional' / (key + '.json')) for key in outcomes}
        save(output / 'additional-complete.json', result)
        return result
    except BaseException:
        stopped.set()
        with guard:
            for child in active:
                if child.poll() is None:
                    child.kill()
        status('interrupted')
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
        signal.signal(signal.SIGTERM, previous_handler)
