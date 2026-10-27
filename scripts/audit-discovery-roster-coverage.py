"""Account for every frozen roster signal without rerunning or relabelling it.

Historical detection outcomes are not current-policy accuracy. Unconfirmed TOIs
are not assigned planet/nonplanet truth; missing rows never leave denominators.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path


def audit(hosts, records):
    by_tic = {h['tic']: h for h in hosts}
    if len(by_tic) != len(hosts):
        raise ValueError('Duplicate manifest TIC')
    seen = set(); counts = defaultdict(Counter); examples = defaultdict(list)
    pipelines = Counter(); states = Counter(); secondary = defaultdict(Counter)
    def visit(host, record):
        state = record.get('state', 'missing_outcome'); states[state] += 1
        pipeline = '+'.join(sorted({p['provenance_name'] for p in host['products']})) or 'none'
        pipelines[pipeline] += 1
        scores = {str(s['toi']): s for s in record.get('scores', [])}
        if len(scores) != len(record.get('scores', [])):
            raise ValueError('Duplicate scored signal')
        if set(scores) - {str(t['toi']) for t in host['references']}:
            raise ValueError('Scored signal outside frozen references')
        for truth in host['references']:
            label = str(truth.get('tfopwg_disp'))
            score = scores.get(str(truth['toi']), {})
            period = truth.get('pl_orbper')
            counts[label]['all_signals'] += 1
            if state != 'complete':
                outcome = 'execution_incomplete'
            elif not score or (score.get('scorable') and not all(k in score for k in
                    ('within_declared_search', 'observable_periodic', 'recovered'))):
                outcome = 'score_incomplete'
            elif not score.get('scorable'):
                outcome = 'reference_unscorable'
            elif not score.get('within_declared_search'):
                outcome = 'outside_period_range'
            elif not score.get('observable_periodic'):
                outcome = 'insufficient_observed_events'
            elif score.get('recovered'):
                outcome = 'eligible_detected'
            else:
                outcome = 'eligible_not_detected'
            counts[label][outcome] += 1
            examples[label + ':' + outcome].append({'tic': host['tic'], 'identity': truth['toi']})
            if state == 'complete' and score.get('scorable'):
                extra = secondary[label]
                extra['below_half_day'] += bool(period is not None and period < .5)
                extra['above_fifteen_days'] += bool(period is not None and period > 15)
                extra['fewer_than_two_events_any_period'] += not bool(score.get('observable_periodic'))
                extra['eligible_alias_only'] += outcome == 'eligible_not_detected' and bool(score.get('aliases'))
                extra['hosts_with_other_available_sectors_signal_count'] += bool(host.get('omitted_sectors'))
    for row in records:
        tic = row['tic']
        if tic in seen or tic not in by_tic:
            raise ValueError('Duplicate or unexpected outcome TIC: ' + tic)
        seen.add(tic)
        host = by_tic[tic]
        if row['references'] != host['references']:
            raise ValueError('Reference identity changed: ' + tic)
        visit(host, row)
    for tic, host in by_tic.items():
        if tic not in seen:
            visit(host, {})
    return {'hosts': len(hosts), 'signals': sum(c['all_signals'] for c in counts.values()),
            'host_execution_states': dict(states), 'host_extractions': dict(pipelines),
            'disjoint_signal_outcomes_by_disposition': dict(counts),
            'overlapping_diagnostics_by_disposition': dict(secondary),
            'examples_up_to_10_each': {k: sorted(v, key=lambda r: (r['tic'], str(r['identity'])))[:10] for k, v in examples.items()},
            'scope': 'Historical native single-sector search, not current covariance-policy accuracy. All manifest signals retained. CP/KP, PC/APC, FP/FA and missing labels remain separate. Temporal coverage does not guarantee detectable depth. Additional sectors are availability, not promised recovery.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hosts', type=Path, required=True)
    parser.add_argument('--outcomes', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    digest = hashlib.sha256()
    def rows():
        with args.outcomes.open('rb') as stream:
            for line in stream:
                digest.update(line)
                yield json.loads(line)
    result = audit(json.loads(args.hosts.read_text()), rows())
    result['hashes'] = {'hosts': hashlib.sha256(args.hosts.read_bytes()).hexdigest(),
                        'outcomes': digest.hexdigest(), 'auditor': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({k: v for k, v in result.items() if k != 'examples_up_to_10_each'}, indent=2))


if __name__ == '__main__':
    main()
