"""Report frozen-panel rescue outcomes without treating unmatched alerts as planets."""
import hashlib
import json
from pathlib import Path
import statistics
import sys


def grade(result):
    before = set(result['review_alert_ranks'])
    after = set(result['experimental_rescue']['alternative_alert_ranks'])
    rows = []
    for score in result['scores']:
        label = score.get('disposition')
        if label not in {'CP', 'KP', 'FP', 'FA', 'EB'}:
            continue
        negative = label in {'FP', 'FA', 'EB'}
        ranks = set(score.get('matched_ranks', []))
        if negative:
            ranks.update(score.get('aliases', []))
        rows.append({'identity': score['toi'], 'label': 'negative' if negative else 'positive',
                     'coverage_eligible': bool(score.get('scorable') and score.get('observable_periodic') and score.get('within_declared_search')),
                     'detected': bool(ranks), 'baseline': bool(ranks & before), 'alternative': bool(ranks & after)})
    return {'references': rows, 'added_alert_ranks': sorted(after-before), 'removed_alert_ranks': sorted(before-after),
            'proposed_rescues': len(result['experimental_rescue']['checks']),
            'passed_rescues': sum(c.get('passed', False) for c in result['experimental_rescue']['checks']),
            'guard_failures': sum(c['state'] != 'evaluated' for c in result['experimental_rescue']['checks'])}


def run(folder, plan_path):
    plan = json.loads(plan_path.read_text()); execution = json.loads((folder/'execution.json').read_text())
    assert hashlib.sha256(plan_path.read_bytes()).hexdigest() == execution['plan_sha256']
    runs = {r['tic']: r for r in execution['executions']}
    assert set(runs) == {h['tic'] for h in plan['hosts']}
    rows = []
    for host in plan['hosts']:
        tic = host['tic']; path = folder/(tic+'-result.json')
        row = {'tic': tic, 'cohort': host['prospective_cohort'], 'execution': runs[tic], 'result_present': path.exists(),
               'planned_reference_count': len(host['references'])}
        if path.exists():
            result = json.loads(path.read_text())
            row.update(result_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), state=result['state'], error=result.get('error'))
            if result['state'] == 'complete':
                row.update(grade(result))
        rows.append(row)
    totals = {}
    for label in ['positive', 'negative']:
        signals = [r for row in rows for r in row.get('references', []) if r['label'] == label and r['coverage_eligible']]
        totals[label] = {'eligible': len(signals), 'detected': sum(r['detected'] for r in signals),
                         'baseline': sum(r['baseline'] for r in signals), 'alternative': sum(r['alternative'] for r in signals),
                         'gained': sum(r['alternative'] and not r['baseline'] for r in signals),
                         'lost': sum(r['baseline'] and not r['alternative'] for r in signals)}
    return {'scope': __doc__, 'plan_sha256': execution['plan_sha256'], 'execution': execution,
            'planned_hosts': len(rows), 'complete_hosts': sum(r.get('state') == 'complete' for r in rows),
            'proposed_rescues': sum(r.get('proposed_rescues', 0) for r in rows),
            'passed_rescues': sum(r.get('passed_rescues', 0) for r in rows), 'totals': totals,
            'median_host_wall_seconds': statistics.median(r['wall_seconds'] for r in runs.values()), 'hosts': rows,
            'limitations': 'Historically exposed prospective regression panel; not independent population accuracy. Negative primary/alias matches do not include all secondary eclipses. Unmatched alerts remain unlabelled. Zero rescue proposals is uninformative about rescue safety.'}


if __name__ == '__main__':
    print(json.dumps(run(Path(sys.argv[1]), Path(sys.argv[2])), indent=2, allow_nan=False))
