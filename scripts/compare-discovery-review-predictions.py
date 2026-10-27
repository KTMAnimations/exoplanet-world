#!/usr/bin/env python3
"""Paired host-level comparison of cached development review predictions.

Intervals condition on already fitted out-of-fold models; they are descriptive
sampling uncertainty, not independent validation or a field-precision estimate.
"""
import argparse
from collections import defaultdict
import hashlib
import importlib.util
import json
from pathlib import Path

import numpy as np

spec = importlib.util.spec_from_file_location('development_audit', Path(__file__).with_name('audit-discovery-development.py'))
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def compare(rows, before, after, threshold=1.5, repetitions=10000, seed=20261027):
    for predictions in (before, after):
        audit.audit(rows, predictions, threshold)  # Development, finite scores, complete identity coverage.
    maps = [{(p['case'], p['rank']): p['score'] for p in predictions} for predictions in (before, after)]
    groups = defaultdict(list)
    for row in rows:
        selected = []
        for scores in maps:
            selected.append([c for c in row.get('candidates', [])
                             if (scores[row['id'], c['rank']] >= threshold
                                 if scores[row['id'], c['rank']] is not None else c['original_native_review'])])
        if row['kind'] in {'native', 'inverted', 'block-permuted'}:
            groups[row['kind']].append({'tic': row['tic'], 'case': row['id'],
                                       'before': bool(selected[0]), 'after': bool(selected[1])})
        for score in row.get('scores', []):
            if not score['common_search_scope']:
                continue
            truth = score['truth']
            label = truth.get('label')
            group = 'injection' if row['kind'] == 'injection' else 'positive' if label == 1 else 'negative' if label == 0 else 'unknown'
            outcome = [any(audit.matches(c['joint_assessment'], truth, group == 'negative') for c in candidates)
                       for candidates in selected]
            groups[group].append({'tic': row['tic'], 'case': row['id'], 'truth': truth,
                                  'before': outcome[0], 'after': outcome[1]})
    result = {}
    for group, entries in sorted(groups.items()):
        hosts = sorted({e['tic'] for e in entries})
        counts = np.array([[sum(e['tic'] == host for e in entries),
                            sum(int(e['after']) - int(e['before']) for e in entries if e['tic'] == host)]
                           for host in hosts], dtype=float)
        # Whole hosts carry all signals and realizations together in both arms.
        rng = np.random.default_rng(seed)
        weights = rng.multinomial(len(hosts), np.full(len(hosts), 1 / len(hosts)), size=repetitions)
        totals = weights @ counts
        intervals = np.quantile(totals[:, 1] / totals[:, 0], [.025, .975]).tolist()
        result[group] = {'eligible': len(entries), 'hosts': len(hosts),
                         'before': sum(e['before'] for e in entries), 'after': sum(e['after'] for e in entries),
                         'gains': sum(e['after'] and not e['before'] for e in entries),
                         'losses': sum(e['before'] and not e['after'] for e in entries),
                         'conditional_host_bootstrap_95_rate_change': intervals,
                         'changed': [e for e in entries if e['before'] != e['after']]}
    return {'scope': __doc__, 'threshold': threshold, 'repetitions': repetitions, 'seed': seed, 'groups': result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('pool', 'before', 'after', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    inputs = {name: getattr(args, name).read_bytes() for name in ('pool', 'before', 'after')}
    result = compare(*(json.loads(inputs[name]) for name in ('pool', 'before', 'after')))
    result['sha256'] = {name: hashlib.sha256(data).hexdigest() for name, data in inputs.items()}
    result['sha256']['evaluator'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({group: {k: v for k, v in summary.items() if k != 'changed'}
                      for group, summary in result['groups'].items()}, indent=2))


if __name__ == '__main__':
    main()
