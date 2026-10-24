#!/usr/bin/env python3
"""Summarize fixed native-classifier selections without treating unknowns as negatives.

Inputs are previously verified diagnostic reports, not new inference. Reference
labels only audit selected anchors; they never select measurements or thresholds.
These tuning summaries do not establish independent planet accuracy.
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path

from discovery_raven_inputs import save, sha, validate_posteriors


def require(condition, message):
    if not condition:
        raise ValueError(message)


def audit(rows, threshold=.5):
    require(math.isfinite(threshold) and 0 <= threshold <= 1, 'Invalid classifier threshold')
    hosts, signals, alerts = set(), [], Counter()
    totals = {label: Counter() for label in ('positive', 'negative', 'unadjudicated')}
    known_alert_groups = Counter()
    for host in rows:
        tic = str(host['tic'])
        require(tic not in hosts, 'Duplicate target across input reports')
        hosts.add(tic)
        references = {str(s['toi']): s for s in host['signals']}
        require(len(references) == len(host['signals']), 'Duplicate reference signal')
        groups, identities = [], set()
        for group in host['groups']:
            identity = group['anchor_id']
            require(identity not in identities, 'Duplicate selected anchor')
            identities.add(identity)
            state = group['state']
            require(state in ('assessed', 'incomplete', 'unsupported', 'pending'), 'Unknown assessment state')
            refs = group['anchor_evaluation_references']
            require(len(refs) == len(set(refs)) and set(refs) <= set(references), 'Unknown or duplicated anchor reference')
            value = validate_posteriors(group['result'])['RAVEN'] if state == 'assessed' else None
            groups.append({'state': state, 'score': value, 'references': refs})
            if value is not None and value >= threshold:
                # A member matching a reference cannot label its nonmatching
                # anchor. Count only the ephemeris actually sent to the model.
                label = references[refs[0]]['label'] if len(refs) == 1 else 'ambiguous' if refs else 'unadjudicated'
                alerts[label] += 1
                if len(refs) == 1:
                    known_alert_groups[(tic, refs[0])] += 1
        for toi, reference in references.items():
            label = reference['label']
            require(label in totals, 'Unknown reference disposition')
            matched = [g for g in groups if toi in g['references']]
            values = [g['score'] for g in matched if g['state'] == 'assessed']
            state = ('above_cutoff' if any(v >= threshold for v in values) else
                     'below_cutoff' if matched and all(g['state'] == 'assessed' for g in matched) else
                     'unresolved')
            totals[label]['reference_signals'] += 1
            totals[label][state] += 1
            totals[label]['signals_with_finite_assessment'] += bool(values)
            signals.append({'tic': tic, 'toi': toi, 'label': label, 'state': state,
                            'coverage': reference.get('coverage'), 'matching_anchors': len(matched),
                            'assessment_states': dict(Counter(g['state'] for g in matched)), 'scores': values})
    return {'threshold': threshold, 'hosts': len(hosts),
            'signal_counts': {label: dict(counts) for label, counts in totals.items()},
            'hypothesis_alert_counts': dict(alerts),
            'known_signals_with_repeated_alerts': sum(n > 1 for n in known_alert_groups.values()),
            'extra_groups_for_known_signals': sum(n - 1 for n in known_alert_groups.values()),
            'signals': signals,
            'scope': 'Diagnostic tuning cohort. Above-cutoff evidence can be established before all work finishes; below-cutoff requires every strictly matching anchor to be assessed. Missing, incomplete and unsupported classifications remain unresolved. Group counts describe review workload; repeated known signals and unadjudicated alerts prevent interpreting them as distinct-planet precision.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', action='append', required=True, type=Path)
    parser.add_argument('--threshold', type=float, default=.5)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    rows, sources = [], []
    for path in args.input:
        before = sha(path)
        report = json.loads(path.read_text())
        require(sha(path) == before, 'Input report changed during reading')
        rows.extend(report['rows'])
        sources.append({'path': str(path.resolve()), 'sha256': before, 'scope': report['scope']})
    result = {**audit(rows, args.threshold), 'source_reports': sources, 'scorer_sha256': sha(__file__)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    save(args.output, result)
    print(json.dumps({k: v for k, v in result.items() if k not in ('signals', 'source_reports')}, indent=2))


if __name__ == '__main__':
    main()
