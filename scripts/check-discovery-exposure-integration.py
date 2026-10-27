"""Three-case bounded development ablation; never changes application policy."""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', MPLBACKEND='Agg')
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
CASES = {'256418577': 'runtime/discovery-roster-smoke-20261027',
         '36574157': 'runtime/discovery-roster-smoke-20261027',
         '137151335': 'runtime/discovery-current-panel-20261027'}
SOURCE = ROOT / 'runtime/discovery-roster-smoke-source-0e73bd0'


def child(output, tic):
    folder = output / tic; folder.mkdir()
    previous = json.loads((ROOT / CASES[tic] / (tic + '-result.json')).read_text())
    host = {k: previous[k] for k in ('tic', 'selected_sectors', 'products', 'references', 'star', 'partition')}
    host['input_sha256'] = {i['product']['dataURL']: i['sha256'] for i in previous['inputs']}
    spec = importlib.util.spec_from_file_location('catalog', SOURCE / 'scripts/benchmark-discovery-catalog.py')
    catalog = importlib.util.module_from_spec(spec); spec.loader.exec_module(catalog)
    catalog.initialize(SOURCE, folder, 'exposure-ablation', 'current-survey')
    from astropy.io import fits
    from leo_vetter.models import TrapezoidModel
    from discovery_integrated_trapezoid import integrated
    original_download, original_model = catalog.download, TrapezoidModel.model
    metadata = {}
    def download(root, product):
        item = original_download(root, product)
        with fits.open(item['path']) as hdus:
            values = [(index, h.header.get('TIMEDEL'), h.header.get('TIMEUNIT')) for index, h in enumerate(hdus)]
        timedel = next((float(value) for _, value, unit in values if value is not None and unit in (None, 'd')), None)
        exposure = product.get('t_exptime')
        if exposure is not None:
            days, basis = float(exposure) / 86400, 'Frozen MAST t_exptime seconds'
        elif timedel is not None:
            days, basis = timedel, 'FITS TIMEDEL days (boxcar time bin approximation)'
        else:
            raise ValueError('No recorded exposure or time-bin width; no inferred cadence allowed')
        if not math.isfinite(days) or days <= 0:
            raise ValueError('Invalid recorded exposure')
        metadata.update(days=days, basis=basis, headers=values, input_sha256=item['sha256'])
        return item
    catalog.download = download
    results = {}
    for mode in ('original', 'integrated'):
        if mode == 'integrated':
            TrapezoidModel.model = lambda self, params, times: integrated(params, times, metadata['days'])
        results[mode] = catalog.run_host(host, folder)
        catalog.write(folder / (mode + '.json'), results[mode])
    TrapezoidModel.model = original_model
    catalog.write(folder / 'metadata.json', metadata)
    for path in (folder / 'runtime', folder / 'working'):
        shutil.rmtree(path, ignore_errors=True)


def run(output):
    output.mkdir(parents=True, exist_ok=False)
    receipt = {'scope': 'Selected development cases: unresolved PC, labelled FP, confirmed Kepler-93 b. No population accuracy claim.',
               'source_revision': '0e73bd0', 'cases': CASES, 'per_case_wall_limit_seconds': 120,
               'hashes': {name: hashlib.sha256((ROOT / 'scripts' / name).read_bytes()).hexdigest()
                          for name in ('check-discovery-exposure-integration.py', 'discovery_integrated_trapezoid.py')}}
    (output / 'plan.json').write_text(json.dumps(receipt, indent=2) + '\n')
    def one(tic):
        start = time.monotonic()
        with (output / (tic + '.log')).open('w') as log:
            try:
                result = subprocess.run([sys.executable, __file__, str(output), '--child', tic],
                                        stdout=log, stderr=subprocess.STDOUT, timeout=120)
                state = 'exited' if result.returncode == 0 else 'failed'
            except subprocess.TimeoutExpired:
                state = 'timeout'
        # Also clean partial downloads after a timeout in this isolated output.
        for path in (output / tic / 'runtime', output / tic / 'working'):
            shutil.rmtree(path, ignore_errors=True)
        row = {'tic': tic, 'execution': state, 'wall_seconds': time.monotonic()-start}
        print(json.dumps(row), flush=True)
        return row
    with ThreadPoolExecutor(max_workers=3) as pool:
        receipt['executions'] = list(pool.map(one, CASES))
    (output / 'execution.json').write_text(json.dumps(receipt, indent=2) + '\n')


if __name__ == '__main__':
    output = Path(sys.argv[1]).resolve()
    if len(sys.argv) > 2:
        child(output, sys.argv[3])
    else:
        run(output)
