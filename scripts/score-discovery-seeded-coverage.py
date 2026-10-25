#!/usr/bin/env python3
"""Score a frozen coverage cohort without treating unfinished work as misses.

The pre-follow-up development union and the uniform follow-up are separate
endpoints. Unknown alert groups remain unadjudicated. This scorer does not choose
search methods, thresholds, source extractions or favourable individual checks.
"""
import argparse
from collections import Counter
import hashlib
import importlib.util
import json
from pathlib import Path
import sys


def read(path):
    return json.loads(Path(path).read_text())


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def require(condition, message):
    if not condition: raise ValueError(message)


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec); spec.loader.exec_module(result)
    return result


def reference_result(tic, truth, previous, found, complete, matcher):
    matched = [c for c in found if matcher(c, truth)]
    reviewed = [c for c in matched if c['decision']['review_alert']]
    return {'tic': tic, 'toi': str(truth['toi']), 'label': previous['label'],
            'previous_detected': previous['detected'], 'previous_review': previous['proposed_review'],
            'followup_detected': bool(matched), 'followup_review': bool(reviewed),
            'union_detected': previous['detected'] or bool(matched),
            'union_review': previous['proposed_review'] or bool(reviewed),
            'followup_fully_evaluated': complete,
            'complete_without_followup_review': complete and not reviewed,
            'unresolved_without_followup_review': not complete and not reviewed,
            'review_evidence': [c['id'] for c in reviewed]}


def summarize(references):
    result = {}
    fields = ('previous_detected', 'previous_review', 'followup_detected', 'followup_review',
              'union_detected', 'union_review', 'followup_fully_evaluated',
              'complete_without_followup_review', 'unresolved_without_followup_review')
    for label in ('positive', 'negative'):
        rows = [r for r in references if r['label'] == label]
        result[label] = {'declared_references': len(rows),
                         **{field: sum(bool(r[field]) for r in rows) for field in fields}}
        # A pending source cannot count as either a scientific rejection or a
        # correctly quiet negative. Show counts until this endpoint is closed.
        all_complete = bool(rows) and all(r['followup_fully_evaluated'] for r in rows)
        result[label]['followup_rate'] = (result[label]['followup_review'] / len(rows) if all_complete else None)
        result[label]['rate_kind'] = 'retention' if label == 'positive' else 'known_negative_alert_rate'
    return result


def group_class(labels):
    labels = set(labels)
    if labels == {'positive'}: return 'known_positive'
    if labels == {'negative'}: return 'known_negative'
    if not labels or labels == {'unadjudicated'}: return 'unadjudicated'
    return 'conflicting_reference_matches'


def score(root, plan_path):
    import numpy as np
    plan = read(plan_path); protocol = read(root / 'protocol.json')
    require(plan['protocol_sha256'] == digest(root / 'protocol.json'), 'Changed frozen scoring protocol.')
    for key in ('cohort', 'prior_review'):
        require(digest(plan[key + '_path']) == plan[key + '_sha256'], 'Changed scoring evidence: ' + key)
    source = Path(protocol['source'])
    runner = module('frozen_seeded_runner', source / 'scripts/run-discovery-seeded-coverage.py')
    runner.verify(root)
    sys.path.insert(0, str(source / 'services/worker'))
    from app.discovery.screening_policy import decide
    from app.discovery.hypothesis_groups import group_hypotheses
    matching = module('frozen_coverage_matching', source / 'scripts/score-discovery-expanded-evaluation.py')
    cohort = read(plan['cohort_path']); previous = read(plan['prior_review_path'])
    hosts = {c['host']['tic']: c['host'] for c in cohort['cases']}
    prior = {(r['tic'], str(r['toi'])): r for r in previous['references']}
    require(len(prior) == len(previous['references']), 'Duplicate fixed reference.')
    require(set(hosts) == {h['tic'] for h in protocol['hosts']}, 'Changed cohort target set.')
    by_host = {}
    for case in protocol['cases']: by_host.setdefault(case['tic'], []).append(case)
    outputs, references, additional, provenance = [], [], [], {}
    seen_prior = set()
    for host_spec in protocol['hosts']:
        tic = host_spec['tic']; host = hosts[tic]
        require(host_spec['partition'] == host['partition'], 'Changed target partition.')
        require(digest(host_spec['manifest']) == host_spec['manifest_sha256'], 'Changed prepared manifest.')
        found, source_states, coverage = [], [], {}
        for case in by_host.get(tic, []):
            folder = root / 'cases' / case['key']
            require(read(folder / 'input.json') == case, 'Changed frozen case specification.')
            prepared = Path(case['prepared'])
            require(digest(prepared / 'input-curves.npz') == case['input_sha256']
                    and digest(prepared / 'input-curves.json') == case['metadata_sha256'], 'Changed prepared photons.')
            states = Counter(); candidate_count = 0
            for number in range(len(case['seeds'])):
                path = folder / f'seed-{number:03}.json'
                row = runner.saved_seed(path, case, number)
                if row is None:
                    states['unvisited'] += 1; continue
                states[row['state']] += 1
                # Read once through the atomic payload. Its canonical digest
                # identifies this snapshot even if a running seed advances.
                provenance[str(path.relative_to(root))] = runner.seed_digest(row)
                for candidate in row.get('candidates', []):
                    require(candidate['decision'] == decide(candidate['vetting'], {'state': 'pending'}),
                            'Saved decision differs from the frozen policy.')
                    identity = f"{case['key']}:seed-{number}:rank-{candidate['rank']}"
                    found.append({**candidate, 'id': identity, 'extraction': case['extraction'],
                                  'sectors': case['sectors'], 'seed_number': number})
                    candidate_count += 1
            source_states.append({'extraction': case['extraction'], 'input_sha256': case['input_sha256'],
                'total_seeds': len(case['seeds']), 'seed_states': dict(states), 'candidates': candidate_count,
                'execution_complete': states['complete'] == len(case['seeds']),
                'input_failures': case.get('input_failures', [])})
            # Only sources with review hypotheses need grouping timestamps.
            if any(c['extraction'] == case['extraction'] and c['decision']['review_alert'] for c in found):
                with np.load(prepared / 'input-curves.npz', allow_pickle=False) as data:
                    rows = data['rows']
                coverage[case['extraction']] = {s: rows[rows[:, 4] == s, 0] for s in case['sectors']}
        complete = bool(source_states) and all(s['execution_complete'] and not s['input_failures'] for s in source_states)
        reviewed = [c for c in found if c['decision']['review_alert']]
        grouped = group_hypotheses([{'id': c['id'], 'ephemeris': c, 'extraction': c['extraction'],
                                    'sectors': c['sectors'], 'snr': c['vetting']['metrics'].get('MES')}
                                   for c in reviewed], coverage)
        by_id = {c['id']: c for c in reviewed}
        for group in grouped['groups']:
            matches = [truth for truth in host['references'] if any(
                matching.match(by_id[identity], truth) for identity in group['member_ids'])]
            group['reference_class'] = group_class(matching.label(t) for t in matches)
            group['matching_references'] = [{'toi': str(t.get('toi')), 'label': matching.label(t)} for t in matches]
        outputs.append({'tic': tic, 'partition': host['partition'], 'sources': source_states,
                        'followup_fully_evaluated': complete, 'measured_hypotheses': len(found),
                        'review_hypotheses': len(reviewed), 'review_groups': grouped,
                        'group_counts': dict(Counter(g['reference_class'] for g in grouped['groups']))})
        for truth in host['references']:
            key = (tic, str(truth.get('toi')))
            if key in prior:
                require(prior[key]['label'] == matching.label(truth), 'Changed reference label.')
                seen_prior.add(key)
                references.append(reference_result(tic, truth, prior[key], found, complete, matching.match))
            else:
                matched = [c for c in found if matching.match(c, truth)]
                additional.append({'tic': tic, 'toi': str(truth.get('toi')), 'label': matching.label(truth),
                    'comparison_scope': 'Outside the fixed eligible reference comparison; retained separately.',
                    'followup_detected': bool(matched),
                    'followup_review': any(c['decision']['review_alert'] for c in matched)})
        print(json.dumps({'tic': tic, 'fully_evaluated': complete, 'seeds': sum(sum(s['seed_states'].values()) for s in source_states),
                          'review_groups': len(grouped['groups'])}), flush=True)
    require(seen_prior == set(prior), 'Fixed comparison references disappeared.')
    terminal = (root / 'complete.json').exists()
    if terminal:
        require(read(root / 'complete.json')['protocol_sha256'] == digest(root / 'protocol.json'), 'Changed terminal receipt.')
    totals = Counter()
    for host in outputs: totals.update(host['group_counts'])
    return {'scope': __doc__, 'coordinator_terminal': terminal,
            'scientific_endpoint_complete': all(h['followup_fully_evaluated'] for h in outputs),
            'protocol_sha256': digest(root / 'protocol.json'), 'scoring_plan_sha256': digest(plan_path),
            'scorer_sha256': digest(__file__), 'matching_source_sha256': digest(source / 'scripts/score-discovery-expanded-evaluation.py'),
            'summary': summarize(references), 'hosts': outputs, 'references': references,
            'additional_references': additional, 'followup_review_group_counts': dict(totals),
            'seed_snapshot_sha256': provenance,
            'limitations': ['The previous endpoint is a saved development union including original, fitted and partial expanded evidence; it is not one uniform reference-only run.',
                'The follow-up uses a fixed method across available prepared extractions. Input failures and unfinished seeds remain explicit.',
                'Multiple reductions of shared observations are not independent photons. Groups retain every original hypothesis.',
                'Known-negative reference alert rates differ from the fraction of all alerts that are false. Unmatched groups remain unadjudicated.',
                'This cohort is tuning. These results do not establish independent accuracy or planet validation.']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = score(args.run, args.plan)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temp = args.output.with_suffix('.tmp')
    temp.write_text(json.dumps(report, indent=2, allow_nan=False) + '\n'); temp.replace(args.output)
    print(json.dumps(report['summary'], indent=2))
