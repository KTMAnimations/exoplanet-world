"""Bounded offline QLP domain-transfer experiment; no production extension."""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', MPLBACKEND='Agg')
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'runtime/discovery-roster-smoke-source-0e73bd0'
PLAN = Path(os.environ.get('EXOPLANET_QLP_EXPERIMENT_PLAN', str(ROOT / 'docs/discovery-qlp-transfer-plan.json'))).resolve()
SEED = 'qlp-domain-transfer-20261027-v1'


def prepare():
    positives_path = ROOT / 'runtime/discovery-qlp-false-audit-20261027/confirmed-qlp-inventory-verified.json'
    hosts_path = ROOT / 'runtime/discovery-full-roster-current-20261027/pinned-hosts.json'
    positives = [h for h in json.loads(positives_path.read_text()) if h['qlp_same_sector'] and h['in_scope_scorable_reference']]
    order = lambda h: hashlib.sha256((SEED + ':' + h['tic']).encode()).hexdigest()
    selected = [{**h, 'cohort': 'confirmed'} for h in sorted(positives, key=order)[:16]]
    hosts = json.loads(hosts_path.read_text()); by_tic = {h['tic']: h for h in hosts}
    sentinels = ['22020459', '372505528', '199162630', '289988797', '289047954', '275562670', '219151731', '264460005']
    selected += [{**by_tic[tic], 'cohort': 'false_alert_sentinel'} for tic in sentinels]
    used = {h['tic'] for h in selected}
    negatives = [h for h in hosts if h['tic'] not in used and len(h['products']) == 1
                 and h['products'][0]['provenance_name'] == 'QLP'
                 and all(p['dataURL'] in h['input_sha256'] for p in h['products'])
                 and any(r.get('tfopwg_disp') in {'FP', 'FA'} and r.get('pl_orbper')
                         and .5 <= r['pl_orbper'] <= 15 and r.get('pl_tranmid') and r.get('pl_trandurh')
                         for r in h['references'])]
    selected += [{**h, 'cohort': 'negative_control'} for h in sorted(negatives, key=order)[:8]]
    if len(selected) != 32 or len({h['tic'] for h in selected}) != 32:
        raise ValueError('Incomplete or overlapping frozen cohort')
    plan = {'scope': 'Selected development domain-transfer comparison: 16 same-sector QLP confirmed hosts, eight known native false-alert sentinels and eight label-selected negative controls. Not independent validation or field precision.',
            'seed': SEED, 'hosts': selected, 'source_revision': '0e73bd0',
            'budget': {'workers': 4, 'per_host_seconds': 90, 'global_seconds': 300},
            'input_manifests': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (positives_path, hosts_path)},
            'experiment': 'Keep QLP metadata truthful. Extend only pipeline.qualified to one QLP sector with the exact original survey options; retain frozen model/thresholds. Baseline current-survey remains out_of_domain with native checks.',
            'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    with PLAN.open('x') as stream:
        stream.write(json.dumps(plan, indent=2) + '\n')


def child(output, tic):
    folder = output / tic; folder.mkdir()
    host = next(h for h in json.loads(PLAN.read_text())['hosts'] if h['tic'] == tic)
    spec = importlib.util.spec_from_file_location('catalog', SOURCE / 'scripts/benchmark-discovery-catalog.py')
    catalog = importlib.util.module_from_spec(spec); spec.loader.exec_module(catalog)
    catalog.initialize(SOURCE, folder, 'qlp-transfer', 'current-survey')
    from app.discovery.covariance import pipeline
    baseline = catalog.run_host(host, folder)
    catalog.write(folder / 'native.json', baseline)
    if baseline['state'] != 'complete':
        return
    # Pin newly fetched alternate QLP products before the experimental arm.
    host = {**host, 'input_sha256': {i['product']['dataURL']: i['sha256'] for i in baseline['inputs']}}
    catalog.write(folder / 'pinned-inputs.json', host['input_sha256'])
    def experimental_qualification(curves, request):
        return bool(request.get('survey') and request.get('shared') and len(curves) == 1
                    and curves[0].get('metadata', {}).get('pipeline') == 'QLP'
                    and request.get('period_min') == .5 and request.get('period_max') == 15
                    and request.get('mask_known') is False)
    pipeline.qualified = experimental_qualification
    experiment = catalog.run_host(host, folder)
    experiment['experimental_domain_extension'] = 'Unvalidated QLP application of frozen SPOC policy; not production eligible'
    catalog.write(folder / 'transfer.json', experiment)


def run(output):
    output.mkdir(parents=True, exist_ok=False)
    plan = json.loads(PLAN.read_text())
    if hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != plan['runner_sha256']:
        raise ValueError('Runner changed after cohort freeze')
    (output / 'plan.json').write_bytes(PLAN.read_bytes())
    started = time.monotonic(); deadline = started + plan['budget']['global_seconds']
    def one(host):
        tic = host['tic']; start = time.monotonic(); remaining = deadline-start
        state = 'not_started_budget'
        if remaining > 0:
            with (output / (tic + '.log')).open('w') as log:
                try:
                    process = subprocess.run([sys.executable, __file__, str(output), '--child', tic],
                                             stdout=log, stderr=subprocess.STDOUT,
                                             timeout=min(remaining, plan['budget']['per_host_seconds']))
                    state = 'exited' if process.returncode == 0 else 'failed'
                except subprocess.TimeoutExpired:
                    state = 'timeout'
        removed = 0
        for path in (output/tic/'runtime', output/tic/'working'):
            removed += sum(p.stat().st_size for p in path.rglob('*') if p.is_file())
            shutil.rmtree(path, ignore_errors=True)
        row = {'tic': tic, 'state': state, 'wall_seconds': time.monotonic()-start, 'temporary_bytes_removed': removed}
        print(json.dumps(row), flush=True)
        return row
    with ThreadPoolExecutor(max_workers=4) as pool:
        executions = list(pool.map(one, plan['hosts']))
    (output / 'execution.json').write_text(json.dumps({'wall_seconds': time.monotonic()-started, 'executions': executions}, indent=2)+'\n')


if __name__ == '__main__':
    if sys.argv[1] == '--prepare':
        prepare()
    elif len(sys.argv) > 2:
        child(Path(sys.argv[1]).resolve(), sys.argv[3])
    else:
        run(Path(sys.argv[1]).resolve())
