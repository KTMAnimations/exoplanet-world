"""Execute the frozen prospective rescue regression within its resource caps."""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', MPLBACKEND='Agg')
import concurrent.futures
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / 'docs/discovery-rescue-prospective-plan.json'


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec); spec.loader.exec_module(value)
    return value


def child(folder, tic):
    plan = json.loads(PLAN.read_text())
    host = next(h for h in plan['hosts'] if h['tic'] == tic)
    h = module('catalog', ROOT / 'scripts/benchmark-discovery-catalog.py')
    guard = module('guard', ROOT / 'scripts/check-discovery-sameperiod-guard.py')
    h.initialize(ROOT, folder, 'rescue-validation', 'current-survey')
    from app.discovery import reports
    from app.discovery.covariance import review
    from app.discovery.covariance.policy import VERSION
    from app.discovery.timing_refinement import mask_origin, selected_candidates
    from app.discovery.investigations import eligible

    def download(root, product):
        filename = product['dataURL'].split('/')[-1]
        parts = filename.split('-'); target = parts[2]
        if not filename.endswith('_lc.fits') or len(target) != 16 or not target.isdigit():
            raise ValueError('Unsupported frozen SPOC product')
        url = 'https://stpubdata.s3.amazonaws.com/tess/public/tid/' + parts[1] + '/' + '/'.join(target[i:i+4] for i in range(0, 16, 4)) + '/' + filename
        path = folder / (tic + '.fits')
        cap = plan['budget']['maximum_new_download_bytes'] // len(plan['hosts'])
        with urllib.request.urlopen(url, timeout=20) as response, path.open('xb') as output:
            count = 0
            while chunk := response.read(65536):
                count += len(chunk)
                if count > cap:
                    raise ValueError('Per-host share of frozen download cap exceeded')
                output.write(chunk)
        return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'product': product}
    h.download = download
    original = h.apply_review_policy
    checks = []
    def apply(result, curves, options, policy):
        original(result, curves, options, policy)
        folder_data = folder / 'working/rescue-validation' / tic
        alternative = copy.deepcopy(result)
        for candidate in alternative['candidates']:
            r = candidate.get('covariance_review', {})
            if not (r.get('version') == VERSION and r.get('origin') == 'native'
                    and 'associated_covariance_rank' in r and r['associated_covariance_rank'] is None
                    and not r['alert'] and candidate.get('vetting', {}).get('status') == 'clear'
                    and review.native_eligible(candidate)):
                continue
            check = {'rank': candidate['rank'], 'state': 'unavailable'}
            checks.append(check)
            try:
                origin = mask_origin(candidate, result['candidates'])
                lane = candidate.get('analysis_lane')
                signals = [c for c in result['candidates'] if c.get('analysis_lane') == lane and not c.get('timing_refinement')]
                if lane == 'baseline':
                    companions = [c for c in signals if c['rank'] < origin]
                elif lane == 'enhanced':
                    companions = [c for c in result['analysis_lanes']['enhanced']['signals'] if c['rank'] != candidate['lane_rank']]
                else:
                    raise ValueError('Unknown native photon lineage')
                kept = [c for c in companions if not guard.same_period(c['period_days'], candidate['period_days'])]
                # Avoid rank collisions between lane-local and merged ranks.
                kept = [{**c, 'rank': -(index+1)} for index, c in enumerate(kept)]
                check['original_companion_periods'] = [c['period_days'] for c in companions]
                check['retained_companion_periods'] = [c['period_days'] for c in kept]
                data = reports.lane_data(folder_data, result, candidate, None)
                if data is None:
                    raise ValueError('Native photon table unavailable')
                assessed = copy.deepcopy(candidate)
                reports.vet_candidate(data, assessed, result, companions=kept)
                passed = assessed['vetting']['status'] == 'clear' and review.native_eligible(assessed)
                check.update(state='evaluated', passed=bool(passed), vetting=assessed['vetting'])
                if passed:
                    candidate['vetting'] = assessed['vetting']
                    r['alert'] = True
            except Exception as exc:
                check['error'] = type(exc).__name__ + ': ' + str(exc)
        apply.alternative_ranks = [c['rank'] for c in selected_candidates(alternative['candidates']) if eligible(alternative, c)]
    apply.alternative_ranks = []
    h.apply_review_policy = apply
    record = h.run_host(host, folder)
    record['experimental_rescue'] = {'checks': checks, 'alternative_alert_ranks': apply.alternative_ranks}
    (folder / (tic + '-result.json')).write_text(json.dumps(record, indent=2, allow_nan=False) + '\n')


def run(folder):
    plan = json.loads(PLAN.read_text()); budget = plan['budget']
    folder.mkdir(parents=True, exist_ok=False)
    receipt = {'plan_sha256': hashlib.sha256(PLAN.read_bytes()).hexdigest(),
               'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
               'source_revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()}
    (folder / 'started.json').write_text(json.dumps(receipt, indent=2))
    deadline = time.monotonic() + budget['global_wall_seconds']
    def one(host):
        tic = host['tic']; start = time.monotonic()
        remaining = deadline - start
        state = 'not_started_global_budget'
        if remaining > 0:
            with (folder / (tic + '.log')).open('w') as log:
                try:
                    process = subprocess.run([sys.executable, __file__, str(folder), '--child', tic],
                                             cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                             timeout=min(remaining, budget['wall_seconds_per_host_including_download']))
                    state = 'completed' if process.returncode == 0 else 'failed'
                except subprocess.TimeoutExpired:
                    state = 'timeout'
        row = {'tic': tic, 'state': state, 'wall_seconds': time.monotonic() - start}
        print(json.dumps(row), flush=True)
        return row
    with concurrent.futures.ThreadPoolExecutor(max_workers=budget['maximum_concurrent_hosts']) as pool:
        receipt['executions'] = list(pool.map(one, plan['hosts']))
    receipt['download_bytes'] = sum(p.stat().st_size for p in folder.glob('*.fits'))
    assert receipt['download_bytes'] <= budget['maximum_new_download_bytes']
    (folder / 'execution.json').write_text(json.dumps(receipt, indent=2) + '\n')


if __name__ == '__main__':
    folder = Path(sys.argv[1]).resolve()
    if len(sys.argv) > 2 and sys.argv[2] == '--child':
        child(folder, sys.argv[3])
    else:
        run(folder)
