"""Fixed positive control for the related-period rescue guard; no search tuning."""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MPLBACKEND='Agg')
import contextlib
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import signal
import sys
import time
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('paired', ROOT / 'scripts/check-discovery-secondary-rescue.py')
paired = importlib.util.module_from_spec(spec); spec.loader.exec_module(paired)


def run(folder):
    os.environ['EXOPLANET_WORLD_WORK_ROOT'] = str((folder / 'guard-working').resolve())
    path = folder / 'sector-11-result.json'
    raw = path.read_text()
    record = json.loads(raw[raw.index('{\n'):])
    item = record['inputs'][0]
    fits = Path(item['path'])
    assert hashlib.sha256(fits.read_bytes()).hexdigest() == item['sha256']
    started = time.monotonic()
    curve = paired.science.load_curve(fits, item['product'], record['tic'])
    result = paired.legacy_search.search([curve], {'signals': [], 'checks': []}, record['search_options'], lambda *_: None)
    table = np.asarray(list(result['csv_data']))
    data = np.rec.fromarrays(table.T, names=result['columns'])
    candidate = next(c for c in record['candidates'] if c['rank'] == 2)
    previous = [c for c in record['candidates'] if c['rank'] < 2 and c.get('analysis_lane') == 'baseline']
    companions = [c for c in previous if not paired.related(c['period_days'], candidate['period_days'])]
    arms = {}
    for name, masking in [('original_previous', previous), ('related_visible', companions)]:
        c = copy.deepcopy(candidate)
        paired.reports.vet_candidate(data, c, record, companions=masking)
        arms[name] = {'masked_ranks': [x['rank'] for x in masking], 'vetting': c['vetting']}
    for metric in ['MES', 'new_MES', 'sig_sec', 'dep_sec']:
        assert abs(arms['original_previous']['vetting']['metrics'][metric] - candidate['vetting']['metrics'][metric]) < 1e-10, metric
    return {'scope': __doc__, 'tic': record['tic'], 'input_sha256': item['sha256'], 'source_result_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), 'source_revision': '507bfaa',
            'candidate': {k: candidate[k] for k in ['rank', 'period_days', 'epoch_btjd', 'duration_hours']},
            'previous_period_days': [c['period_days'] for c in previous], 'arms': arms, 'seconds': time.monotonic() - started,
            'limitations': 'One selected positive control. The original period, epoch, duration and detrended photons are identical between arms; only the companion mask changes. No population performance estimate.'}


if __name__ == '__main__':
    def timeout(*_):
        raise TimeoutError('Fixed control exceeded 60-second wall budget')
    signal.signal(signal.SIGALRM, timeout); signal.alarm(60)
    with contextlib.redirect_stdout(sys.stderr):
        result = run(Path(sys.argv[1]))
    print(json.dumps(result, indent=2, allow_nan=False))
