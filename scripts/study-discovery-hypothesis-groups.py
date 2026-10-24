#!/usr/bin/env python3
"""Compare shared-campaign display grouping with the frozen alert grouping.

This audits completed tuning hosts. Labels are read only after grouping; all
original hypotheses survive. No benchmark endpoint or production policy changes.
"""
import argparse
from collections import Counter
import importlib.util
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/worker'))
from app.discovery.hypothesis_groups import group_hypotheses

spec = importlib.util.spec_from_file_location('scoring', Path(__file__).with_name('score-discovery-expanded-evaluation.py'))
score = importlib.util.module_from_spec(spec)
spec.loader.exec_module(score)


def run(cohort, evaluation):
    original = score.read(cohort / 'protocol.json')
    protocol = score.read(evaluation / 'protocol.json')
    score.require(protocol['parent_cohort_protocol_sha256'] == score.sha(cohort / 'protocol.json'),
                  'Changed frozen cohort')
    hosts = {case['host']['tic']: case['host'] for case in original['cases']}
    score.require(len(hosts) == len(original['cases']) == len(protocol['cases'])
                  and set(hosts) == {case['tic'] for case in protocol['cases']},
                  'Changed or duplicated cohort membership')
    rows = []
    totals, states = Counter(), Counter()
    for case in protocol['cases']:
        tic = case['tic']
        folder = evaluation / 'cases' / tic
        if not (folder / 'outcome.json').exists():
            states['pending'] += 1
            continue
        outcome = score.read(folder / 'outcome.json')
        states[outcome['state']] += 1
        if outcome['state'] not in ('complete', 'adopted_complete'):
            continue
        score.require(outcome['protocol_sha256'] == score.sha(evaluation / 'protocol.json')
                      and outcome['tic'] == tic, 'Changed outcome identity')
        found, times, issues = score.load_completed(case, folder, outcome)
        manifest = score.read(outcome['manifest'] if outcome['state'] == 'adopted_complete'
                              else case['manifest'])
        coverage = {}
        for extraction in manifest['extractions']:
            with np.load(Path(extraction['prepared']) / 'input-curves.npz', allow_pickle=False) as data:
                photons = data['rows']
            coverage[extraction['name']] = {int(s): photons[photons[:, 4] == s, 0]
                                           for s in np.unique(photons[:, 4])}
        clear = [p for p in found if p['original_clear'] or p['fitted_clear']]
        by_id = {p['provenance']['id']: p for p in clear}
        hypotheses = [{**p['provenance'], 'ephemeris': p['primary'],
                       'snr': next((v['snr'] for v in p['variants'] if v.get('snr') is not None), 0)}
                      for p in clear]
        grouped = group_hypotheses(hypotheses, coverage)
        members = [identity for group in grouped['groups'] for identity in group['member_ids']]
        score.require(len(members) == len(by_id) and set(members) == set(by_id),
                      'Grouping removed or repeated evidence')
        # Labels enter only this evaluation, after the label-free groups exist.
        refs = hosts[tic]['references']
        classified = Counter()
        reference_groups = Counter()
        mixed_reference_groups = []
        groups = []
        for group in grouped['groups']:
            variants = [v for identity in group['member_ids'] for v in by_id[identity]['variants']]
            matched = [truth for truth in refs if any(score.match(v, truth) for v in variants)]
            labels = {score.label(truth) for truth in matched}
            disposition = next(iter(labels)) if len(labels) == 1 else 'ambiguous' if labels else 'unadjudicated'
            classified[disposition] += 1
            identities = [str(truth['toi']) for truth in matched]
            reference_groups.update(identities)
            if len(identities) > 1:
                mixed_reference_groups.append({'anchor_id': group['anchor_id'], 'references': identities})
            groups.append({**group, 'evaluation_label': disposition, 'evaluation_references': identities})
        legacy, audit = score.alert_audit(clear, refs, np.unique(np.concatenate(list(times.values()))))
        matched_before = {str(t['toi']) for t in refs if any(score.match(v, t) for p in clear for v in p['variants'])}
        score.require(matched_before == set(reference_groups), 'Grouping lost a reference recovery')
        counts = {'input_clear_hypotheses': len(clear), 'frozen_alert_groups': sum(legacy.values()),
                  'shared_campaign_groups': len(groups), 'matched_references': len(reference_groups),
                  'frozen_extra_reference_groups': audit['extra_groups_matching_one_reference'],
                  'shared_extra_reference_groups': sum(n - 1 for n in reference_groups.values()),
                  'groups_matching_multiple_known_references': len(mixed_reference_groups)}
        totals.update(counts)
        rows.append({'tic': tic, 'counts': counts, 'group_labels': dict(classified),
                     'mixed_reference_groups': mixed_reference_groups, 'groups': groups,
                     'method_issues': dict(issues)})
    return {'scope': __doc__, 'protocol_sha256': score.sha(evaluation / 'protocol.json'),
            'implementation_sha256': score.sha(ROOT / 'services/worker/app/discovery/hypothesis_groups.py'),
            'scorer_sha256': score.sha(Path(__file__).with_name('score-discovery-expanded-evaluation.py')),
            'cohort_states': dict(states), 'totals': dict(totals), 'rows': rows}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cohort', required=True, type=Path)
    parser.add_argument('--evaluation', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    report = run(args.cohort, args.evaluation)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix('.tmp')
    temporary.write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
    temporary.replace(args.output)
    print(json.dumps({k: v for k, v in report.items() if k != 'rows'}, indent=2))
