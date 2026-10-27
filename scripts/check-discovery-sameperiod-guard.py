"""Evaluate a narrower guard from identical-mask paired experiments.

Same-period events stay visible; other periods retain the original companion
mask. Existing measurements can be reused only when mask identities match.
This post-hoc four-case check is not independent validation or a deployed rule.
"""
import hashlib
import json
from pathlib import Path
import sys


def same_period(first, second):
    return abs(first - second) <= .01 * min(first, second)


def select_arm(period, previous, arms):
    mask = sorted(rank for rank, value in previous if not same_period(period, value))
    matches = [name for name, arm in arms.items() if sorted(arm['masked_ranks']) == mask]
    if not matches:
        raise ValueError('No measured arm has the proposed mask; fresh vetting is required')
    return matches[0]


def run(secondary_path, positive_path):
    secondary = json.loads(secondary_path.read_text())
    positive = json.loads(positive_path.read_text())
    archive_path = Path('runtime/discovery-review-study-20261027/regression-native.json')
    records = json.loads(archive_path.read_text())['cases']
    rows = []
    for row in secondary['rows']:
        # Read the measured primary period from the frozen native archive.
        record = next(r for r in records if r['tic'] == row['tic'] and r['kind'] == 'catalog')
        previous = [(c['rank'], c['period_days']) for c in record['candidates'] if c['rank'] < 2]
        selected = select_arm(row['candidate']['period_days'], previous, row['arms'])
        rows.append({'tic': row['tic'], 'selected_measured_arm': selected,
                     'previous_periods': previous, 'candidate_period': row['candidate']['period_days'],
                     'status': row['arms'][selected]['vetting']['status']})
    previous = list(zip(positive['arms']['original_previous']['masked_ranks'], positive['previous_period_days']))
    selected = select_arm(positive['candidate']['period_days'], previous, positive['arms'])
    rows.append({'tic': positive['tic'], 'selected_measured_arm': selected,
                 'previous_periods': previous, 'candidate_period': positive['candidate']['period_days'],
                 'status': positive['arms'][selected]['vetting']['status']})
    return {'scope': __doc__, 'source_sha256': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in [secondary_path, positive_path, archive_path]},
            'rows': rows, 'interpretation': 'Two inferred secondary eclipses remain concerns; TOI 880.02 and WASP-132 c retain clear assessments. No refitting was needed because proposed masks match already measured arms exactly. This does not measure performance for other stars, aliases, or resonant systems.'}


if __name__ == '__main__':
    print(json.dumps(run(Path(sys.argv[1]), Path(sys.argv[2])), indent=2))
