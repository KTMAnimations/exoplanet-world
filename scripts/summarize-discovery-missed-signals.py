"""Paired detection/regression accounting for the frozen targeted cohort."""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys


def summarize(root):
    plan = json.loads((root / 'plan.json').read_text())
    totals = defaultdict(Counter); rows = []; coverage_changes = []
    for host in plan['hosts']:
        cohort = host['historical_cohort']
        path = root / (host['tic'] + '-result.json')
        current = json.loads(path.read_text()) if path.exists() else {}
        current_scores = {str(s['toi']): s for s in current.get('scores', [])}
        pairs = []
        for old in host['historical_scores']:
            now = current_scores.get(str(old['toi']))
            if now and any(old.get(k) != now.get(k) for k in ('scorable', 'observable_periodic', 'within_declared_search', 'covered_events')):
                coverage_changes.append({'tic': host['tic'], 'identity': old['toi']})
            relevant_label = old.get('disposition') in ({'FP', 'FA'} if cohort == 'detected_negative' else {'CP', 'KP'})
            target = bool(relevant_label and old.get('scorable') and old.get('observable_periodic')
                          and old.get('within_declared_search')
                          and bool(old.get('recovered')) == (cohort != 'missed_positive'))
            pair = {'identity': old['toi'], 'disposition': old.get('disposition'), 'stratum_target': target,
                    'historical': old, 'current': now}
            pairs.append(pair)
            if target:
                c = totals[cohort]; c['planned_signals'] += 1
                if current.get('state') != 'complete' or now is None:
                    c['incomplete'] += 1
                else:
                    c['completed_signals'] += 1
                    c['current_strict_detections'] += bool(now.get('recovered'))
                    c['current_strict_review_alerts'] += bool(now.get('retained_for_review'))
                    c['current_alias_review_alerts'] += bool(now.get('alias_review_ranks'))
        rows.append({'tic': host['tic'], 'cohort': cohort, 'state': current.get('state', 'missing'),
                     'error': current.get('error'), 'review_state': (current.get('covariance_review') or {}).get('state'),
                     'all_alert_ranks': current.get('review_alert_ranks', []), 'pairs': pairs,
                     'result_sha256': hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None})
    return {'scope': plan['scope'], 'plan_sha256': hashlib.sha256((root / 'plan.json').read_bytes()).hexdigest(),
            'execution': json.loads((root / 'execution.json').read_text()), 'target_counts': dict(totals),
            'host_states': dict(Counter(r['state'] for r in rows)), 'coverage_changes': coverage_changes, 'hosts': rows,
            'interpretation': 'Targeted reused regression selected on historical outcomes, not independent accuracy or alert precision. Stratum target denominators include failed/missing current cases. Other signals remain in paired records. Historical native retention and current investigation eligibility are different endpoints; only strict detections are compared directly.'}


if __name__ == '__main__':
    print(json.dumps(summarize(Path(sys.argv[1])), indent=2, allow_nan=False))
