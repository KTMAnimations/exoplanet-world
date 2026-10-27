"""Run a bounded current-survey pilot on preselected, hash-verified FITS inputs.

The plan must supply items in the archived quality-manifest format, source_commit,
wall_limit_seconds_per_host, and maximum_concurrent_hosts. No catalog fetch or
target substitution occurs. This script does not establish sample independence.
"""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', MPLBACKEND='Agg')
import concurrent.futures
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


def child(plan_path, tic):
    plan = json.loads(plan_path.read_text())
    item = next(x for x in plan['items'] if x['tic'] == tic)
    path = Path(item['path'])
    if hashlib.sha256(path.read_bytes()).hexdigest() != item['sha256']:
        raise ValueError('FITS hash mismatch')
    spec = importlib.util.spec_from_file_location('catalog_benchmark', ROOT/'scripts/benchmark-discovery-catalog.py')
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)
    harness.initialize(ROOT, plan_path.parent, 'current-pilot', 'current-survey')
    harness.download = lambda root, product: {'path':str(path), 'sha256':item['sha256'], 'product':product}
    references = [{'toi':r['name'], 'tfopwg_disp':r['disposition'], 'pl_orbper':r['period_days'],
                   'pl_tranmid':r['epoch_btjd']+2457000, 'pl_trandurh':r['duration_hours']}
                  for r in item['references']]
    host = {'tic':tic, 'selected_sectors':[item['sector']], 'star':item['star'],
            'products':[item['product']], 'references':references, 'partition':'previously-examined-pilot'}
    record = harness.run_host(host, plan_path.parent)
    (plan_path.parent/f'{tic}-result.json').write_text(json.dumps(record,indent=2,allow_nan=False)+'\n')


def run(plan_path):
    plan = json.loads(plan_path.read_text())
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if revision != plan['source_commit']:
        raise ValueError('Source revision differs from frozen plan')
    outputs = [plan_path.parent/f'{i["tic"]}-result.json' for i in plan['items']]
    if any(p.exists() for p in outputs):
        raise ValueError('Pilot already has results; use a new plan directory rather than overwrite')
    def one(item):
        started = time.monotonic()
        with (plan_path.parent/f'{item["tic"]}.log').open('w') as log:
            try:
                result = subprocess.run([sys.executable,__file__,str(plan_path),'--child',item['tic']],
                                        stdout=log,stderr=subprocess.STDOUT,timeout=plan['wall_limit_seconds_per_host'],cwd=ROOT)
                status = 'child_completed' if result.returncode == 0 else 'child_failed'
            except subprocess.TimeoutExpired:
                status = 'pilot_wall_timeout'
        record = {'tic':item['tic'], 'execution_state':status, 'wall_seconds':time.monotonic()-started}
        print(json.dumps(record),flush=True)
        return record
    with concurrent.futures.ThreadPoolExecutor(max_workers=plan['maximum_concurrent_hosts']) as pool:
        executions = list(pool.map(one,plan['items']))
    receipt = {'plan_sha256':hashlib.sha256(plan_path.read_bytes()).hexdigest(),
               'script_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
               'source_commit':revision, 'executions':executions}
    (plan_path.parent/'execution.json').write_text(json.dumps(receipt,indent=2)+'\n')


if __name__ == '__main__':
    plan_path = Path(sys.argv[1]).resolve()
    if len(sys.argv)>2 and sys.argv[2]=='--child':
        child(plan_path,sys.argv[3])
    else:
        run(plan_path)
