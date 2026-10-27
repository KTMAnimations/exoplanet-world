"""Paired LEO re-vetting at fixed timings with related-period events visible.

Diagnostic only: no production thresholds, model, or catalogue labels changed.
The original mask arm is retained and compared with stored native measurements.
"""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MPLBACKEND='Agg')
import contextlib
import copy
import hashlib
import json
from pathlib import Path
import signal
import sys
import time
import urllib.request
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/worker'))
from app.discovery import science, legacy_search, reports


def related(first, second):
    ratio = max(first, second) / min(first, second)
    return abs(ratio - round(ratio)) <= .01 * ratio


def run(folder):
    os.environ['EXOPLANET_WORLD_WORK_ROOT'] = str((folder / 'working').resolve())
    source = ROOT / 'runtime/discovery-review-study-20261027'
    manifest = json.loads((source / 'regression-manifest.json').read_text())
    records = json.loads((source / 'regression-native.json').read_text())['cases']
    rows = []
    for tic in ['186000935', '75490265', '34077285']:
        item = next(x for x in manifest['inputs'] if x['tic'] == tic)
        record = next(x for x in records if x['tic'] == tic and x['kind'] == 'catalog')
        path = folder / (tic + '.fits')
        if not path.exists():
            with urllib.request.urlopen(item['download_url'], timeout=30) as response:
                path.write_bytes(response.read())
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item['sha256']
        started = time.monotonic()
        curve = science.load_curve(path, item['product'], tic)
        result = legacy_search.search([curve], {'signals': [], 'checks': []},
                                     {'period_min': .5, 'period_max': 15., 'trend_days': 2., 'mask_known': False}, lambda *_: None)
        table = np.asarray(list(result['csv_data']))
        data = np.rec.fromarrays(table.T, names=result['columns'])
        candidate = next(c for c in record['candidates'] if c['rank'] == 2)
        original = [c for c in record['candidates'] if c['rank'] < 2]
        # Same 1% integer-ratio exclusion already used by covariance companion
        # selection: competing phases must stay visible during this check.
        companions = [c for c in original if not related(c['period_days'], candidate['period_days'])]
        arms = {}
        for name, masking in [('original_previous', original), ('related_visible', companions)]:
            c = copy.deepcopy(candidate)
            reports.vet_candidate(data, c, {'tic': tic, 'star': item['star'], 'candidates': record['candidates']}, companions=masking)
            arms[name] = {'masked_ranks': [x['rank'] for x in masking], 'vetting': c['vetting']}
        for metric in ['MES', 'new_MES', 'sig_sec', 'dep_sec']:
            assert abs(arms['original_previous']['vetting']['metrics'][metric] - candidate['vetting']['metrics'][metric]) < 1e-10, (tic, metric)
        primary = record['candidates'][0]
        secondary_phase = primary['vetting']['metrics'].get('phs_sec')
        observed_phase = ((candidate['epoch_btjd'] - primary['epoch_btjd']) / primary['period_days']) % 1
        rows.append({'tic': tic, 'input_sha256': item['sha256'], 'download_url': item['download_url'],
                     'candidate': {k: candidate[k] for k in ['rank', 'period_days', 'epoch_btjd', 'duration_hours']},
                     'stored_vetting': candidate['vetting'], 'references': item['references'],
                     'phase_relative_to_primary': observed_phase, 'primary_measured_secondary_phase': secondary_phase,
                     'arms': arms, 'seconds': time.monotonic() - started})
    return {'scope': __doc__, 'rows': rows, 'script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'source_revision': '92c9532', 'limitations': 'Three selected cases. This is not a population evaluation. Catalogues describe primary events; secondary associations here are inferred from stored phase and same-period evidence.'}


if __name__ == '__main__':
    folder = Path(sys.argv[1]); folder.mkdir(parents=True, exist_ok=True)
    def timeout(*_):
        raise TimeoutError('Fixed experiment exceeded 180-second wall budget')
    signal.signal(signal.SIGALRM, timeout); signal.alarm(180)
    with contextlib.redirect_stdout(sys.stderr):
        result = run(folder)
    print(json.dumps(result, indent=2, allow_nan=False))
