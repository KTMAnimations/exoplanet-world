"""Bounded WASP-132 paper-input comparison using the current pipeline, not TLS.

Three fixed arms: sector 11 (2 min), sector 38 (20 s), and both. All use the
same search/review policy. Reports explicitly retain selected sector coverage;
passing two input files does not establish that the search combined both.
"""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MPLBACKEND='Agg')
import hashlib
import contextlib
import importlib.util
import json
from pathlib import Path
import signal
import sys

ROOT=Path(__file__).resolve().parents[1]


def run(folder,arm):
    inputs=json.loads((folder/'paper-inputs.json').read_text())
    plan=json.loads((ROOT/'runtime/discovery-current-panel-20261027/plan.json').read_text())
    item=next(x for x in plan['items'] if x['tic']=='127530399')
    audit=json.loads((ROOT/'runtime/discovery-current-panel-20261027/timing-audit.json').read_text())
    refs=[r['published_reference'] for r in audit['references'] if r['tic']==item['tic']]
    selected=[r for r in inputs if arm=='both' or r['sector']==int(arm)]
    for r in selected:
        assert hashlib.sha256(Path(r['path']).read_bytes()).hexdigest()==r['sha256']
    spec=importlib.util.spec_from_file_location('catalog',ROOT/'scripts/benchmark-discovery-catalog.py')
    h=importlib.util.module_from_spec(spec);spec.loader.exec_module(h)
    h.initialize(ROOT,folder,'paper-'+arm,'current-survey')
    def download(root,product):
        r=next(x for x in selected if x['product']==product)
        return {'path':r['path'],'sha256':r['sha256'],'product':product}
    h.download=download
    host={'tic':item['tic'],'star':item['star'],'products':[r['product'] for r in selected],
          'selected_sectors':[r['sector'] for r in selected],
          'references':[{'toi':r['name'],'tfopwg_disp':r['disposition'],'pl_orbper':r['period_days'],
                         'pl_tranmid':r['epoch_btjd']+2457000,'pl_trandurh':r['duration_hours']} for r in refs]}
    # Explicit experimental budget instead of the harness's larger general cap.
    original_budget=h.start_budget
    def budget():
        previous=original_budget();signal.setitimer(signal.ITIMER_REAL,120);return previous
    h.start_budget=budget
    result=h.run_host(host,folder)
    result['experiment']={'scope':__doc__,'arm':arm,'wall_budget_seconds':120,
                          'paper':'https://arxiv.org/abs/2205.02501','script_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    return result


if __name__=='__main__':
    # Upstream fit diagnostics must not corrupt the machine-readable result.
    with contextlib.redirect_stdout(sys.stderr):
        result=run(Path(sys.argv[1]),sys.argv[2])
    print(json.dumps(result,indent=2,allow_nan=False))
