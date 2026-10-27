#!/usr/bin/env python3
"""Attribute misses using saved development hypotheses and out-of-fold scores.

No searches, fitting or threshold selection. Eligibility is taken from the
frozen pre-filter coverage record; hypotheses are rematched by ephemeris because
the pool's inherited matched_ranks refer to an earlier candidate collection.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path


def matches(candidate, truth, aliases=False):
    period = truth['period_days']
    ratio = candidate['period_days'] / period
    offset = abs((candidate['epoch_btjd'] - truth['epoch_btjd'] + period / 2) % period - period / 2)
    return offset <= truth['duration_hours'] / 24 and any(
        abs(ratio / alias - 1) <= .001 for alias in ((1, .5, 2) if aliases else (1,)))


def audit(rows, predictions, threshold=1.5):
    if any(row['partition'] != 'development' for row in rows):
        raise ValueError('This diagnostic accepts development data only.')
    if len({row['id'] for row in rows}) != len(rows):
        raise ValueError('Duplicate case identity')
    scores = {}
    for row in predictions:
        key = (row['case'], row['rank'])
        if key in scores:
            raise ValueError('Duplicate prediction identity')
        if row['score'] is not None and not math.isfinite(row['score']):
            raise ValueError('Nonfinite prediction score')
        scores[key] = row
    expected = {(r['id'], c['rank']) for r in rows for c in r.get('candidates', [])}
    if expected != set(scores):
        raise ValueError('Predictions do not cover exactly the saved candidate pool')
    counts, misses = defaultdict(Counter), []
    for row in rows:
        for score in row.get('scores', []):
            if not score['common_search_scope']:
                continue
            truth = score['truth']
            label = truth.get('label')
            group = ('injection' if row['kind'] == 'injection' else
                     'positive' if label == 1 else 'negative' if label == 0 else 'unknown')
            matched, alerts = [], []
            for candidate in row.get('candidates', []):
                prediction = scores[(row['id'], candidate['rank'])]
                if prediction['tic'] != row['tic'] or prediction['origin'] != candidate['origin']:
                    raise ValueError('Prediction metadata disagrees with candidate identity')
                if not matches(candidate['joint_assessment'], truth, group == 'negative'):
                    continue
                matched.append(candidate)
                value = prediction['score']
                retained = value >= threshold if value is not None else candidate['original_native_review']
                if retained:
                    alerts.append(candidate)
            summary = counts[group]
            summary['eligible'] += 1
            summary['matching_hypothesis'] += bool(matched)
            summary['retained'] += bool(alerts)
            summary['absent_from_candidate_pool'] += not matched
            summary['rejected_in_review'] += bool(matched) and not alerts
            if group in {'positive', 'injection'} and not alerts:
                debug = [c for c in row.get('debug_top100', []) if matches(c, truth)]
                misses.append({'case': row['id'], 'tic': row['tic'], 'truth': truth,
                               'stage': 'review' if matched else 'candidate_pool',
                               'matching_debug_peaks': len(debug),
                               'scores': [scores[(row['id'], c['rank'])]['score'] for c in matched]})
    return {'threshold': threshold, 'states': dict(Counter(r['state'] for r in rows)),
            'groups': dict(counts), 'misses': misses,
            'scope': 'Development-only, saved fitted-hypothesis and out-of-fold review diagnostic. '
                     'Not independent validation, initial-search recall, or field alert precision. '
                     'Missing injection constructions remain in states, not eligible denominators.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pool', type=Path, required=True)
    parser.add_argument('--predictions', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    pool, predictions = args.pool.read_bytes(), args.predictions.read_bytes()
    result = audit(json.loads(pool), json.loads(predictions))
    result['sha256'] = {'pool': hashlib.sha256(pool).hexdigest(),
                        'predictions': hashlib.sha256(predictions).hexdigest(),
                        'audit': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + '\n')
    print(json.dumps(result['groups'], indent=2))


if __name__ == '__main__':
    main()
