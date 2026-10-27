"""Bounded mixed-extraction smoke test of the first 12 frozen roster hosts.

This is an operational/regression check, not an independent accuracy estimate.
Use a dedicated output directory and a committed, isolated source snapshot.
"""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', MPLBACKEND='Agg')
import concurrent.futures
from collections import Counter, defaultdict
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time


def summarize(output):
    plan = json.loads((output / 'plan.json').read_text())
    execution = json.loads((output / 'execution.json').read_text())
    rows, counts = [], defaultdict(Counter)
    for host in plan['hosts']:
        path = output / (host['tic'] + '-result.json')
        result = json.loads(path.read_text()) if path.exists() else {}
        row = {'tic': host['tic'], 'state': result.get('state', 'no_result'),
               'error': result.get('error'), 'pipeline': [p['provenance_name'] for p in host['products']],
               'review_state': (result.get('covariance_review') or {}).get('state'),
               'alert_ranks': result.get('review_alert_ranks', []), 'scores': result.get('scores', []),
               'result_sha256': hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None}
        rows.append(row)
        scores = {s['toi']: s for s in row['scores']}
        for truth in host['references']:
            score = scores.get(truth['toi'], {})
            counter = counts[str(truth.get('tfopwg_disp'))]
            counter['all_references'] += 1
            counter['scorable'] += bool(score.get('scorable'))
            covered = bool(score.get('observable_periodic') and score.get('within_declared_search'))
            counter['coverage_eligible'] += covered
            counter['covered_detections'] += covered and bool(score.get('recovered'))
            counter['covered_alerts'] += covered and bool(score.get('retained_for_review'))
    return {'scope': plan['scope'], 'execution': execution, 'planned_hosts': len(plan['hosts']),
            'states': dict(Counter(r['state'] for r in rows)),
            'review_states': dict(Counter(str(r['review_state']) for r in rows)),
            'signals_by_disposition': dict(counts), 'hosts': rows,
            'plan_sha256': hashlib.sha256((output / 'plan.json').read_bytes()).hexdigest(),
            'interpretation': 'Operational smoke test, not population accuracy. CP/KP are confirmed labels; PC/APC are unconfirmed. Zero alerts cannot establish precision. Out-of-domain covariance review uses existing native checks.'}


def child(source, output, tic):
    spec = importlib.util.spec_from_file_location('catalog', source / 'scripts/benchmark-discovery-catalog.py')
    catalog = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(catalog)
    catalog.initialize(source, output, 'roster-smoke', 'current-survey')
    host = next(h for h in json.loads((output / 'plan.json').read_text())['hosts'] if h['tic'] == tic)
    record = catalog.run_host(host, output)
    catalog.write(output / (tic + '-result.json'), record)


def run(source, output, manifest):
    output.mkdir(parents=True, exist_ok=False)
    frozen = json.loads(manifest.read_text())
    hosts = frozen['hosts'] if isinstance(frozen, dict) else frozen[:12]
    if not 1 <= len(hosts) <= 64 or any('input_sha256' not in h for h in hosts):
        raise ValueError('Requires 1–64 byte-pinned hosts in frozen manifest order')
    if len({h['tic'] for h in hosts}) != len(hosts):
        raise ValueError('Duplicate host in bounded plan')
    plan = {'hosts': hosts, 'manifest_sha256': hashlib.sha256(manifest.read_bytes()).hexdigest(),
            'source_files': {str(p.relative_to(source)): hashlib.sha256(p.read_bytes()).hexdigest()
                             for p in sorted(source.rglob('*')) if p.is_file()},
            'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'budget': {'workers': 4, 'total_seconds': 300, 'per_host_seconds': 75,
                       'cache_bytes': 512 * 1024**2},
            'scope': frozen['scope'] if isinstance(frozen, dict) else 'First 12 frozen hosts; no selection by result. Reused regression data, not independent accuracy.',
            'selection': frozen.get('selection') if isinstance(frozen, dict) else None}
    (output / 'plan.json').write_text(json.dumps(plan, indent=2) + '\n')
    start = time.monotonic()
    deadline = start + plan['budget']['total_seconds']
    def one(host):
        tic = host['tic']; started = time.monotonic()
        remaining = deadline - started
        state = 'not_started_budget'
        if remaining > 0:
            with (output / (tic + '.log')).open('w') as log:
                try:
                    completed = subprocess.run([sys.executable, __file__, str(source), str(output), '--child', tic],
                                               stdout=log, stderr=subprocess.STDOUT,
                                               timeout=min(remaining, plan['budget']['per_host_seconds']))
                    state = 'exited' if completed.returncode == 0 else 'process_failed'
                except subprocess.TimeoutExpired:
                    state = 'timeout'
        row = {'tic': tic, 'execution': state, 'wall_seconds': time.monotonic() - started}
        print(json.dumps(row), flush=True)
        return row
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        executions = list(pool.map(one, hosts))
    receipt = {'executions': executions, 'wall_seconds': time.monotonic() - start}
    # Only this isolated run's downloaded/temporary data; keep JSON and logs.
    receipt['temporary_bytes_removed'] = 0
    for directory in [output / 'runtime', output / 'working']:
        receipt['temporary_bytes_removed'] += sum(p.stat().st_size for p in directory.rglob('*') if p.is_file())
        shutil.rmtree(directory, ignore_errors=True)
    (output / 'execution.json').write_text(json.dumps(receipt, indent=2) + '\n')


if __name__ == '__main__':
    if sys.argv[1] == '--summarize':
        print(json.dumps(summarize(Path(sys.argv[2])), indent=2, allow_nan=False))
        sys.exit(0)
    source, output = map(lambda value: Path(value).resolve(), sys.argv[1:3])
    if sys.argv[3] == '--child':
        child(source, output, sys.argv[4])
    else:
        run(source, output, Path(sys.argv[3]).resolve())
