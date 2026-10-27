"""Report both QLP arms with unchanged-coverage and input-identity checks."""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys


def summarize(root):
    plan = json.loads((root/'plan.json').read_text())
    counts = defaultdict(Counter); rows = []; violations = []
    for host in plan['hosts']:
        cohort = host['cohort']; arms = {}; c = counts[cohort]; c['planned_hosts'] += 1
        for arm in ('native', 'transfer'):
            path = root/host['tic']/(arm+'.json')
            arms[arm] = json.loads(path.read_text()) if path.exists() else {}
        native, transfer = arms['native'], arms['transfer']
        complete = all(r.get('state') == 'complete' for r in arms.values())
        c['paired_complete_hosts'] += complete
        if complete:
            if [(i['product']['dataURL'], i['sha256']) for i in native['inputs']] != [(i['product']['dataURL'], i['sha256']) for i in transfer['inputs']]:
                violations.append({'tic':host['tic'],'kind':'input_bytes'})
        pairs = []
        scores = {arm:{str(s['toi']):s for s in r.get('scores',[])} for arm,r in arms.items()}
        for truth in host['references']:
            label = truth.get('tfopwg_disp')
            if label not in ({'CP','KP'} if cohort=='confirmed' else {'FP','FA'}):
                continue
            c['planned_reference_signals'] += 1
            a,b = scores['native'].get(str(truth['toi']),{}),scores['transfer'].get(str(truth['toi']),{})
            eligible = bool(a.get('scorable') and a.get('within_declared_search') and a.get('observable_periodic'))
            c['baseline_coverage_eligible'] += eligible
            if complete and any(a.get(k)!=b.get(k) for k in ('scorable','within_declared_search','observable_periodic','covered_events')):
                violations.append({'tic':host['tic'],'identity':truth['toi'],'kind':'coverage'})
            if eligible and complete:
                c['paired_eligible_signals'] += 1
                for arm,score in [('native',a),('transfer',b)]:
                    c[arm+'_strict_detected'] += bool(score.get('recovered'))
                    c[arm+'_strict_alerted'] += bool(score.get('retained_for_review'))
                    c[arm+'_alias_alerted'] += bool(score.get('alias_review_ranks'))
                c['strict_alert_gains'] += bool(b.get('retained_for_review')) and not bool(a.get('retained_for_review'))
                c['strict_alert_losses'] += bool(a.get('retained_for_review')) and not bool(b.get('retained_for_review'))
            pairs.append({'identity':truth['toi'],'label':label,'native':a or None,'transfer':b or None})
        rows.append({'tic':host['tic'],'cohort':cohort,'states':{arm:r.get('state','missing') for arm,r in arms.items()},
                     'errors':{arm:r.get('error') for arm,r in arms.items()},'pairs':pairs,
                     'alert_ranks':{arm:r.get('review_alert_ranks',[]) for arm,r in arms.items()},
                     'review_states':{arm:(r.get('covariance_review') or {}).get('state') for arm,r in arms.items()},
                     'result_hashes':{arm:hashlib.sha256((root/host['tic']/(arm+'.json')).read_bytes()).hexdigest()
                                      for arm in arms if (root/host['tic']/(arm+'.json')).exists()}})
    return {'scope':plan['scope'],'execution':json.loads((root/'execution.json').read_text()),
            'counts':dict(counts),'comparison_valid':not violations,'identity_or_coverage_violations':violations,'hosts':rows,
            'plan_sha256':hashlib.sha256((root/'plan.json').read_bytes()).hexdigest(),
            'interpretation':'Unvalidated transfer of a frozen SPOC model to QLP. Enriched, reused controls and selected false-alert sentinels are not field precision or independent validation. Failed and missing hosts remain planned; conditional paired counts require both arms complete. No production change.'}


if __name__=='__main__':
    print(json.dumps(summarize(Path(sys.argv[1])),indent=2,allow_nan=False))
