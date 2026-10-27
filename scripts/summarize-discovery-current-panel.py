"""Summarize frozen pilot coverage and matched signals, not field precision."""
import copy
import hashlib
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'services/worker'))
from app.discovery.investigations import eligible
from app.discovery.timing_refinement import selected_candidates


def alert_ranks(result, native=False):
    data = copy.deepcopy(result)
    if native:
        data['candidates'] = [c for c in data['candidates'] if c.get('covariance_review', {}).get('origin') != 'covariance']
        for c in data['candidates']:
            c.pop('covariance_review', None)
    return {c['rank'] for c in selected_candidates(data['candidates']) if eligible(data, c)}


def grade(result):
    native, current = alert_ranks(result, True), alert_ranks(result)
    signals = []
    for score in result['scores']:
        negative = score.get('disposition') in {'FP','FA','EB'}
        positive = score.get('disposition') in {'CP','KP'}
        if not (positive or negative):
            continue
        ranks = set(score.get('matched_ranks', []))
        if negative:
            ranks.update(score.get('aliases', []))
        signals.append({'identity':score['toi'], 'label':'negative' if negative else 'positive',
                        'scorable':score['scorable'], 'covered_events':score.get('covered_events'),
                        'eligible_coverage':bool(score.get('scorable') and score.get('observable_periodic') and score.get('within_declared_search')),
                        'detected':bool(ranks), 'native_alert':bool(ranks & native), 'current_alert':bool(ranks & current)})
    return {'native_alert_ranks':sorted(native),'current_alert_ranks':sorted(current),'signals':signals}


def summarize(folder):
    plan = json.loads((folder/'plan.json').read_text())
    execution = json.loads((folder/'execution.json').read_text())
    executions = {r['tic']:r for r in execution['executions']}
    rows = []
    for item in plan['items']:
        path = folder/f"{item['tic']}-result.json"
        row = {'tic':item['tic'],'cohort':item.get('cohort','unlabelled'), 'execution':executions.get(item['tic']), 'result_present':path.exists()}
        if path.exists():
            result = json.loads(path.read_text())
            row.update(state=result['state'], error=result.get('error'), result_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                       covariance_state=(result.get('covariance_review') or {}).get('state'),
                       stage_seconds={k:result.get(k) for k in ('search_seconds','vetting_seconds','review_seconds')})
            if result['state']=='complete':
                row.update(grade(result))
        rows.append(row)
    totals = {}
    for label in ('positive','negative'):
        signals = [s for row in rows for s in row.get('signals',[]) if s['label']==label]
        covered = [s for s in signals if s['eligible_coverage']]
        totals[label] = {'graded_signals':len(signals),'coverage_eligible_signals':len(covered),
                         'detected':sum(s['detected'] for s in covered), 'native_alerts':sum(s['native_alert'] for s in covered),
                         'current_alerts':sum(s['current_alert'] for s in covered),
                         'gained':sum(s['current_alert'] and not s['native_alert'] for s in covered),
                         'lost':sum(s['native_alert'] and not s['current_alert'] for s in covered)}
    seconds = [r['wall_seconds'] for r in execution['executions']]
    return {'scope':plan['scope'], 'plan_sha256':hashlib.sha256((folder/'plan.json').read_bytes()).hexdigest(),
            'source_commit':plan['source_commit'],'planned_hosts':len(plan['items']),
            'complete_hosts':sum(r.get('state')=='complete' for r in rows),
            'covariance_complete_hosts':sum(r.get('covariance_state')=='complete' for r in rows),
            'median_wall_seconds':statistics.median(seconds), 'maximum_wall_seconds':max(seconds),
            'matched_signal_counts':totals,'hosts':rows,
            'interpretation':'Previously evaluated stratified regression panel. Native baseline uses production eligibility with covariance annotations removed and covariance-only hypotheses excluded. Negative matches include half/double aliases. Unlabelled/unmatched alerts are not false positives. Coverage-ineligible, missing and failed hosts remain explicit. No independent accuracy or field precision claim.'}


if __name__=='__main__':
    print(json.dumps(summarize(Path(sys.argv[1])),indent=2,allow_nan=False))
