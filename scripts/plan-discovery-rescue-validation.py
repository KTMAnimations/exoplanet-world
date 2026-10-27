"""Freeze a bounded, outcome-independent cohort for prospective rescue regression.

Historical catalogue-wide searching means this is not an untouched population.
No detection outcomes or classifier scores are read to select this cohort.
"""
import collections
import hashlib
import json
from pathlib import Path
import sys

SEED = 'same-period-rescue-prospective-20261027-v1'


def select(roster, binaries, excluded, per_group=16):
    groups = collections.defaultdict(list)
    skipped = collections.Counter()
    roster_tics = {str(h['tic']) for h in roster}
    for source, hosts in [('toi', roster), ('eb', binaries)]:
        for host in hosts:
            tic = str(host['tic'])
            if source == 'eb' and tic in roster_tics:
                skipped['eb_host_also_in_TOI_roster'] += 1
                continue
            if tic in excluded:
                skipped['excluded_training_or_recent_regression'] += 1
                continue
            products = host.get('products', [])
            if len(products) != 1 or products[0].get('provenance_name') != 'SPOC':
                skipped['outside_single_sector_SPOC_scope'] += 1
                continue
            labels = {r.get('tfopwg_disp') for r in host['references']}
            if source == 'eb':
                group = 'eb'
            elif labels & {'CP', 'KP'} and not labels & {'FP', 'FA'}:
                group = 'positive'
            elif labels & {'FP', 'FA'} and not labels & {'CP', 'KP'}:
                group = 'false-positive'
            else:
                skipped['unadjudicated_or_mixed_labels'] += 1
                continue
            groups[group].append(host)
    selected, used = [], set()
    for group in ['positive', 'false-positive', 'eb']:
        pool = sorted(groups[group], key=lambda h: hashlib.sha256((SEED + ':' + str(h['tic'])).encode()).hexdigest())
        taken = [h for h in pool if str(h['tic']) not in used][:per_group]
        if len(taken) != per_group:
            raise ValueError('Insufficient eligible hosts in ' + group)
        selected.extend({**h, 'prospective_cohort': group} for h in taken)
        used.update(str(h['tic']) for h in taken)
    return selected, dict(skipped), {k: len(v) for k, v in groups.items()}


def run(archive):
    sources = {
        'roster': archive / 'baseline-single-sector-hosts.json',
        'binaries': archive / 'eb-cohort-manifest.json',
        'model': Path('services/worker/app/discovery/covariance/frozen_policy.json'),
        'regression': Path('runtime/discovery-review-study-20261027/regression-manifest.json'),
    }
    values = {k: json.loads(p.read_text()) for k, p in sources.items()}
    training = set(values['model']['model']['training_hosts'])
    regression = {str(x['tic']) for x in values['regression']['inputs']}
    excluded = training | regression | {'127530399', '186000935', '75490265', '34077285'}
    selected, skipped, pools = select(values['roster'], values['binaries']['hosts'], excluded)
    historical_roster = {str(h['tic']) for h in values['roster']}
    return {'scope': __doc__, 'seed': SEED, 'source_revision': '768c599',
            'input_sha256': {k: hashlib.sha256(p.read_bytes()).hexdigest() for k, p in sources.items()},
            'excluded_hosts': sorted(excluded), 'eligible_pools': pools, 'skipped': skipped,
            'historical_roster_overlap': sorted(str(h['tic']) for h in selected if str(h['tic']) in historical_roster),
            'historical_other_exposure': 'Not exhaustively reconstructed; absence from roster overlap is not proof of no prior exposure.',
            'budget': {'maximum_hosts': 48, 'maximum_concurrent_hosts': 4, 'wall_seconds_per_host_including_download': 60,
                       'global_wall_seconds': 900, 'maximum_new_download_bytes': 536870912, 'replacement_hosts': 0},
            'rule': {'preserve_existing_alerts': True, 'proposal': 'Only native assessments with clear complete checks, existing MES/event eligibility, no associated covariance hypothesis, and a current frozen-model veto.',
                     'guard': 'Obtain a complete assessment on identical lane photons with same-period previous events visible (abs(P1-P2) <= .01*min(P1,P2)). Other previous masks remain unchanged. Require clear complete eligible assessment; unavailable or timed-out check does not add an alert.',
                     'score': 'No retraining, model feature change, score threshold change, or removal of existing alerts.'},
            'evaluation': ['Report every planned host, input failure, timeout and coverage-ineligible reference.',
                           'Report matched positive gains/losses and negative primary/alias alerts; do not call unmatched alerts false or true planets.',
                           'Inspect every added alert for secondary-eclipse association and retain that evidence separately from frozen primary labels.',
                           'No production promotion or independent accuracy claim based only on this small, historically exposed panel.',
                           'If no eligible rescue proposals occur, report an uninformative test; do not expand or replace the cohort automatically.'],
            'hosts': selected}


if __name__ == '__main__':
    print(json.dumps(run(Path(sys.argv[1])), indent=2, allow_nan=False))
