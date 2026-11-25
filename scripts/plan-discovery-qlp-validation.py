"""Freeze a larger disjoint-host QLP transfer regression, without score tuning."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEED = 'qlp-disjoint-validation-20261027-v1'


def prepare():
    paths = {'model': ROOT/'services/worker/app/discovery/covariance/frozen_policy.json',
             'regression': ROOT/'runtime/discovery-review-study-20261027/regression-manifest.json',
             'pilot': ROOT/'docs/discovery-qlp-transfer-plan.json',
             'targeted': ROOT/'docs/discovery-missed-signal-plan.json',
             'rescue': ROOT/'docs/discovery-rescue-prospective-plan.json',
             'positive_inventory': ROOT/'runtime/discovery-qlp-false-audit-20261027/confirmed-qlp-inventory-verified.json',
             'roster': ROOT/'runtime/discovery-full-roster-current-20261027/pinned-hosts.json',
             'runner': ROOT/'scripts/check-discovery-qlp-transfer.py'}
    values = {k:json.loads(p.read_text()) for k,p in paths.items() if k!='runner'}
    excluded = {str(t) for t in values['model']['model']['training_hosts']}
    excluded.update(str(h['tic']) for h in values['regression']['inputs'])
    for key in ('pilot','targeted','rescue'):
        excluded.update(str(h['tic']) for h in values[key]['hosts'])
    pools = {'confirmed': [], 'negative_control': []}
    for host in values['positive_inventory']:
        labels = {r.get('tfopwg_disp') for r in host['references']}
        if (host['tic'] not in excluded and host['qlp_same_sector'] and host['in_scope_scorable_reference']
                and not labels & {'FP','FA'}):
            pools['confirmed'].append(host)
    for host in values['roster']:
        labels = {r.get('tfopwg_disp') for r in host['references']}
        if (host['tic'] not in excluded and len(host['products'])==1
                and host['products'][0]['provenance_name']=='QLP' and not labels & {'CP','KP'}
                and all(p['dataURL'] in host['input_sha256'] for p in host['products'])
                and any(r.get('tfopwg_disp') in {'FP','FA'} and r.get('pl_orbper')
                        and .5<=r['pl_orbper']<=15 and r.get('pl_tranmid') and r.get('pl_trandurh') for r in host['references'])):
            pools['negative_control'].append(host)
    hosts=[]
    for cohort, pool in pools.items():
        chosen=sorted(pool,key=lambda h:hashlib.sha256((SEED+':'+h['tic']).encode()).hexdigest())[:32]
        if len(chosen)!=32:raise ValueError('Insufficient pool: '+cohort)
        hosts.extend({**h,'cohort':cohort} for h in chosen)
    if len({h['tic'] for h in hosts})!=64:raise ValueError('Overlapping cohort')
    return {'scope':'64-host frozen QLP transfer regression excluding model training, 648-host regression, pilot and recent targeted/rescue cohorts. Historical catalogue-wide exposure still exists: not an untouched independent population or field-precision estimate.',
            'seed':SEED,'hosts':hosts,'source_revision':'0e73bd0','excluded_hosts':sorted(excluded),
            'eligible_pools':{k:len(v) for k,v in pools.items()},
            'budget':{'workers':4,'per_host_seconds':90,'global_seconds':480},
            'runner_sha256':hashlib.sha256(paths['runner'].read_bytes()).hexdigest(),
            'source_hashes':{k:hashlib.sha256(p.read_bytes()).hexdigest() for k,p in paths.items()},
            'experiment':'Exact pilot QLP applicability extension; unchanged frozen SPOC model, threshold, period range and native checks. Labels withheld from search/review.',
            'gates':['Every eligible retained confirmed signal must remain retained; aggregate gains cannot hide losses.',
                     'No newly alerted labelled false reference, including scored aliases.',
                     'Report all planned cases, coverage changes, changed bytes, failures, and new unmatched alerts.',
                     'Passing these regression gates alone does not prove field precision or complete the larger goal.']}


if __name__=='__main__':
    result=prepare()
    path=ROOT/'docs/discovery-qlp-validation-plan.json'
    with path.open('x') as stream:stream.write(json.dumps(result,indent=2)+'\n')
    print(json.dumps({'eligible_pools':result['eligible_pools'],'excluded_hosts':len(result['excluded_hosts']),'budget':result['budget']},indent=2))
