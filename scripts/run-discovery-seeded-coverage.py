#!/usr/bin/env python3
"""Run the same resumable blind follow-up across a declared photon cohort.

The manifest supplies input/result paths and identities, never scoring labels.
All available independent extractions and every grouped blind seed are visited.
Original search evidence remains separate and immutable. Chunked workers keep
long hosts from monopolizing execution; interrupted seeds remain unresolved.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
from importlib.metadata import version, PackageNotFoundError
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / 'services/worker'))


def read(path):
    return json.loads(Path(path).read_text())


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temp.replace(path)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def seed_digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def dependencies():
    result = {}
    for name in ('numpy', 'scipy', 'astropy', 'lightkurve', 'leo-vetter', 'batman-package', 'lmfit'):
        try: result[name] = version(name)
        except PackageNotFoundError: result[name] = 'absent'
    return result


def saved_seed(path, case, number):
    if not path.exists(): return None
    stored = read(path); payload = stored['payload']
    require(seed_digest(payload) == stored['sha256'], 'Changed published seed.')
    require(payload['seed'] == case['seeds'][number] and payload['input_sha256'] == case['input_sha256'],
            'Changed seed identity.')
    return payload


def load_seeds(spec):
    import numpy as np
    from app.discovery.science import same_signal
    from app.discovery.seeded_coverage import blind_seed
    root = Path(spec['seed_results'])
    complete, settings, index = (read(root / name) for name in ('complete.json', 'settings.json', 'index.json'))
    require(digest(root / 'settings.json') == complete['settings_sha256']
            and digest(root / 'index.json') == complete['index_sha256'], 'Changed seed search receipts.')
    manifest_path = Path(spec['seed_manifest']); manifest = read(manifest_path)
    require(digest(manifest_path) == settings['manifest_sha256'], 'Changed seed search manifest.')
    require(manifest['tic'] == spec['tic'] and manifest['partition'] == settings['partition'] == spec['partition'],
            'Seed search belongs to another target or partition.')
    require(not manifest['options']['mask_known'], 'Catalogue-masked searches cannot seed this blind evaluation.')
    require(len(manifest['extractions']) == 1, 'Declare one discovery campaign for seed grouping.')
    item = manifest['extractions'][0]; folder = Path(item['prepared']); expected = settings['inputs'][item['name']]
    meta = read(folder / 'input-curves.json')
    require(digest(folder / 'input-curves.npz') == expected['arrays_sha256'] == meta['arrays_sha256']
            and digest(folder / 'input-curves.json') == expected['metadata_sha256'], 'Changed seed search photons.')
    require(meta['tic'] == spec['tic'] and meta['partition'] == spec['partition'], 'Changed seed photon identity.')
    with np.load(folder / 'input-curves.npz', allow_pickle=False) as data:
        times = np.unique(data['rows'][:, 0])
    span = float(np.ptp(times))
    require(math.isfinite(span) and span > 0, 'No discovery time span.')
    proposals, lineage = [], {}
    for identity, entry in index.items():
        path = root / 'methods' / (identity + '.json')
        require(digest(path) == entry['sha256'], 'Changed completed seed method.')
        record = read(path); lineage[identity] = entry['sha256']
        if record['state'] != 'complete': continue
        for candidate in record['result']['candidates']:
            seed = blind_seed(candidate)
            seed.update({k: candidate.get(k) for k in ('depth_ppm', 'snr', 'transits')})
            seed['source'] = {'method': identity, 'rank': candidate['rank'], 'profile': record['profile']}
            proposals.append(seed)
    def strength(seed):
        value = seed['snr']
        return value if isinstance(value, (int, float)) and math.isfinite(value) else -float('inf')
    proposals.sort(key=lambda c: (-strength(c), c['period_days'], c['epoch_btjd'], c['source']['method']))
    seeds = []
    for proposal in proposals:
        duplicate = next((s for s in seeds if same_signal(s, proposal, times)), None)
        if duplicate is None:
            seeds.append({**proposal, 'equivalent_saved_proposals': []})
        else:
            duplicate['equivalent_saved_proposals'].append(proposal['source'])
    for number, seed in enumerate(seeds): seed['seed_number'] = number
    return seeds, span, {'settings_sha256': digest(root / 'settings.json'),
                         'index_sha256': digest(root / 'index.json'), 'methods': lineage}


def freeze(manifest_path, output, workers, chunk_size, seconds):
    import numpy as np
    manifest = read(manifest_path)
    require(set(manifest) == {'cases'}, 'Cohort manifest may contain only blind case specifications.')
    specs = manifest['cases']
    require(len({s['tic'] for s in specs}) == len(specs), 'Duplicate target.')
    cases, tasks, hosts = [], [], []
    for spec in specs:
        require(set(spec) == {'tic', 'partition', 'manifest', 'seed_manifest', 'seed_results'},
                'Case specification contains unexpected fields; scoring labels must stay separate.')
        require(str(spec['tic']).isdigit() and spec['partition'] in ('development', 'tuning', 'sealed-test', 'validation', 'test'),
                'Invalid blind identity or partition.')
        seeds, span, lineage = load_seeds(spec)
        expanded = read(spec['manifest'])
        require(expanded['tic'] == spec['tic'] and expanded['partition'] == spec['partition'], 'Changed expanded identity.')
        require(not expanded['options']['mask_known'], 'Expanded photons must not use catalogue masks.')
        extractions = [e for e in expanded['extractions'] if e['name'] != 'reference'] or expanded['extractions']
        require(len({e['name'] for e in extractions}) == len(extractions), 'Duplicate extraction.')
        hosts.append({**spec, 'manifest_sha256': digest(spec['manifest']),
                      'planned_extractions': [e['name'] for e in extractions],
                      'input_coverage': expanded.get('input_coverage'),
                      'state': 'prepared' if extractions else 'no_prepared_extractions'})
        for extraction in extractions:
            name = extraction['name']
            require(name in ('reference', 'SPOC', 'TESS-SPOC', 'QLP'), 'Unsupported extraction identity.')
            folder = Path(extraction['prepared']); meta = read(folder / 'input-curves.json')
            require(meta['tic'] == spec['tic'] and meta['partition'] == spec['partition']
                    and meta['state'] in ('prepared', 'prepared_partial'), 'Changed expanded photon identity.')
            require(digest(folder / 'input-curves.npz') == meta['arrays_sha256'], 'Changed expanded photons.')
            with np.load(folder / 'input-curves.npz', allow_pickle=False) as data:
                require(data['columns'].tolist() == ['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector'],
                        'Unsupported photon columns.')
                sectors = [int(s) for s in np.unique(data['rows'][:, 4])]
            key = spec['tic'] + '-' + name
            case = {**spec, 'key': key, 'extraction': name, 'prepared': str(folder),
                    'input_sha256': meta['arrays_sha256'], 'metadata_sha256': digest(folder / 'input-curves.json'),
                    'sectors': sectors, 'input_failures': meta.get('input_failures', []),
                    'star': expanded.get('star', {}), 'stellar_source': expanded.get('stellar_source', 'MAST TIC'),
                    'manifest_sha256': digest(spec['manifest']), 'seeds': seeds, 'training_span': span,
                    'seed_lineage': lineage}
            cases.append(case)
            for start in range(0, len(seeds), chunk_size):
                tasks.append({'case': key, 'seeds': list(range(start, min(len(seeds), start + chunk_size)))})
    tasks.sort(key=lambda t: (t['seeds'][0], t['case']))
    protocol = {'scope': __doc__, 'manifest_sha256': digest(manifest_path), 'script_sha256': digest(__file__),
                'revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=SOURCE, text=True).strip(),
                'source': str(SOURCE), 'source_files': {str(p.relative_to(SOURCE)): digest(p)
                    for p in sorted((SOURCE / 'services/worker/app/discovery').glob('*.py'))},
                'dependencies': dependencies(), 'python': sys.version, 'workers': workers, 'chunk_size': chunk_size,
                'chunk_seconds': seconds, 'hosts': hosts, 'cases': cases, 'tasks': tasks,
                'method': 'Every grouped original blind seed; every available independent prepared extraction; blind-seeded-coverage-1; unchanged joint-flux-raven-review-2; original results remain separate.',
                'missing_extractions': 'No unavailable extraction is replaced or silently claimed evaluated; preparation coverage remains in each source manifest.'}
    output.mkdir(parents=True, exist_ok=False)
    save(output / 'protocol.json', protocol)
    for case in cases: save(output / 'cases' / case['key'] / 'input.json', case)
    return {'hosts': len(specs), 'extraction_cases': len(cases), 'tasks': len(tasks),
            'seeds': sum(len(c['seeds']) for c in cases)}


def verify(output):
    protocol = read(output / 'protocol.json')
    require(digest(__file__) == protocol['script_sha256'], 'Runner changed; use a new frozen run.')
    require(protocol['dependencies'] == dependencies() and protocol['python'] == sys.version,
            'Scientific environment changed; use a new frozen run.')
    for path, expected in protocol['source_files'].items():
        require(digest(SOURCE / path) == expected, 'Scientific source changed; use a new frozen run.')
    return protocol


def worker(output, task_number):
    import numpy as np
    from app.discovery import reports, seeded_coverage
    protocol = verify(output); task = protocol['tasks'][task_number]
    folder = output / 'cases' / task['case']; case = read(folder / 'input.json')
    require(case == next(c for c in protocol['cases'] if c['key'] == task['case']), 'Changed frozen case.')
    source = Path(case['prepared'])
    require(digest(source / 'input-curves.npz') == case['input_sha256']
            and digest(source / 'input-curves.json') == case['metadata_sha256'], 'Changed frozen photons.')
    with np.load(source / 'input-curves.npz', allow_pickle=False) as packed: rows = packed['rows']
    curves = [dict(time=rows[rows[:, 4] == s, 0], raw=rows[rows[:, 4] == s, 1],
                   flux=rows[rows[:, 4] == s, 2], error=rows[rows[:, 4] == s, 3], sector=s) for s in case['sectors']]
    for number in task['seeds']:
        path = folder / f'seed-{number:03}.json'
        old = saved_seed(path, case, number)
        if old is not None and old['state'] == 'complete': continue
        start = time.monotonic()
        entry = {'seed': case['seeds'][number], 'input_sha256': case['input_sha256'], 'state': 'running'}
        def checkpoint(result):
            entry.update(result); payload = reports.json_numbers(entry)
            # One atomic artifact keeps the checkpoint and its integrity
            # receipt together if a process dies during publication.
            save(path, {'payload': payload, 'sha256': seed_digest(payload)})
        try:
            result = seeded_coverage.follow_seed(curves, entry['seed'], case['training_span'],
                {'tic': case['tic'], 'star': case['star'], 'stellar_source': case['stellar_source']}, checkpoint=checkpoint)
            entry.update(result, state='complete')
        except Exception as error:
            entry.update(state='failed', error=type(error).__name__ + ': ' + str(error))
        entry['seconds'] = time.monotonic() - start; checkpoint({})


def run(output):
    import fcntl
    lock = (output / '.lock').open('a'); fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    protocol = verify(output); started = time.time()
    cases = {c['key']: c for c in protocol['cases']}
    for case in cases.values():
        folder = Path(case['prepared'])
        require(digest(folder / 'input-curves.npz') == case['input_sha256']
                and digest(folder / 'input-curves.json') == case['metadata_sha256'], 'Changed frozen photons.')
    save(output / 'process.json', {'pid': os.getpid(), 'started_at': started})
    env = os.environ.copy()
    for name in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'MKL_NUM_THREADS', 'NUMBA_NUM_THREADS'):
        env[name] = '1'
    def launch(number):
        task = protocol['tasks'][number]; prefix = output / 'tasks' / f'{number:05}'
        prefix.parent.mkdir(exist_ok=True)
        case = cases[task['case']]
        prior = [saved_seed(output / 'cases' / task['case'] / f'seed-{n:03}.json', case, n) for n in task['seeds']]
        if all(p is not None and p['state'] == 'complete' for p in prior):
            return {**task, 'task': number, 'state': 'terminal', 'exit_code': 0, 'seconds': 0., 'reused': True}
        begin = time.monotonic()
        with prefix.with_suffix('.log').open('a') as log:
            child = subprocess.Popen([sys.executable, __file__, 'worker', '--output', str(output), '--task', str(number)],
                                     env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            save(prefix.with_suffix('.process.json'), {'pid': child.pid, 'started_at': time.time()})
            try:
                code = child.wait(timeout=protocol['chunk_seconds']); state = 'terminal' if code == 0 else 'failed'
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGTERM)
                try: child.wait(timeout=5)
                except subprocess.TimeoutExpired: os.killpg(child.pid, signal.SIGKILL); child.wait()
                code, state = child.returncode, 'timeout_unresolved'
        result = {**task, 'task': number, 'state': state, 'exit_code': code, 'seconds': time.monotonic() - begin}
        save(prefix.with_suffix('.json'), result)
        return result
    done = []
    with ThreadPoolExecutor(max_workers=protocol['workers']) as pool:
        for future in as_completed([pool.submit(launch, n) for n in range(len(protocol['tasks']))]):
            done.append(future.result())
            save(output / 'status.json', {'state': 'running', 'started_at': started, 'finished': len(done),
                 'total': len(protocol['tasks']), 'counts': {s: sum(r['state'] == s for r in done)
                     for s in ('terminal', 'failed', 'timeout_unresolved')}})
            print(json.dumps(done[-1]), flush=True)
    verify(output)
    save(output / 'complete.json', {'state': 'terminal', 'started_at': started, 'finished_at': time.time(),
                                  'protocol_sha256': digest(output / 'protocol.json'), 'results': done})
    save(output / 'status.json', {'state': 'terminal', 'started_at': started, 'finished_at': time.time(),
         'finished': len(done), 'total': len(protocol['tasks']),
         'counts': {s: sum(r['state'] == s for r in done) for s in ('terminal', 'failed', 'timeout_unresolved')}})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('freeze', 'run', 'worker'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--manifest', type=Path)
    parser.add_argument('--workers', type=int, choices=range(1, 9), default=4)
    parser.add_argument('--chunk-size', type=int, choices=range(1, 9), default=4)
    parser.add_argument('--chunk-seconds', type=int, choices=range(30, 1801), default=240)
    parser.add_argument('--task', type=int)
    args = parser.parse_args()
    if args.command == 'freeze':
        require(args.manifest is not None, 'Freeze needs a blind cohort manifest.')
        print(json.dumps(freeze(args.manifest, args.output, args.workers, args.chunk_size, args.chunk_seconds)))
    elif args.command == 'run': run(args.output)
    else:
        require(args.task is not None and args.task >= 0, 'Worker needs a task number.')
        worker(args.output, args.task)
