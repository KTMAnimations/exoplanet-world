"""Freeze a bounded current-pipeline regression from historical outcome strata."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

SEED = 'current-missed-signal-regression-20261027-v1'


def plan(hosts, records):
    by_tic = {h['tic']: h for h in hosts}
    groups = {k: [] for k in ('missed_positive', 'recovered_positive', 'detected_negative')}
    seen = set()
    for row in records:
        if row['tic'] not in by_tic or row['tic'] in seen:
            raise ValueError('Unexpected or duplicate historical host')
        seen.add(row['tic'])
        if row['state'] != 'complete':
            continue
        eligible = [s for s in row['scores'] if s.get('scorable') and s.get('within_declared_search') and s.get('observable_periodic')]
        for group, labels, detected in [('missed_positive', {'CP', 'KP'}, False),
                                         ('recovered_positive', {'CP', 'KP'}, True),
                                         ('detected_negative', {'FP', 'FA'}, True)]:
            if any(s.get('disposition') in labels and bool(s.get('recovered')) == detected for s in eligible):
                groups[group].append({**by_tic[row['tic']], 'historical_cohort': group,
                                      'historical_scores': row['scores']})
    selected, used = [], set()
    for group, count in [('missed_positive', 24), ('recovered_positive', 16), ('detected_negative', 24)]:
        ordered = sorted(groups[group], key=lambda h: hashlib.sha256((SEED + ':' + h['tic']).encode()).hexdigest())
        chosen = [h for h in ordered if h['tic'] not in used][:count]
        if len(chosen) != count:
            raise ValueError('Insufficient hosts for frozen stratum: ' + group)
        selected.extend(chosen); used.update(h['tic'] for h in chosen)
    return {'scope': '64-host targeted historical regression: 24 missed CP/KP hosts, 16 recovered CP/KP hosts, 24 detected FP/FA hosts. All selection uses old outcomes only. Reused data; not independent accuracy or field precision.',
            'selection': {'seed': SEED, 'eligible_pools': {k: len(v) for k, v in groups.items()},
                          'selected_extractions': dict(Counter(p['provenance_name'] for h in selected for p in h['products'])),
                          'overlap_policy': 'Distinct TICs; missed positives then recovered positives then negatives.'},
            'hosts': selected}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('hosts', 'outcomes', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    digest = hashlib.sha256()
    def rows():
        with args.outcomes.open('rb') as stream:
            for line in stream:
                digest.update(line); yield json.loads(line)
    result = plan(json.loads(args.hosts.read_text()), rows())
    result['selection']['hashes'] = {'hosts': hashlib.sha256(args.hosts.read_bytes()).hexdigest(),
                                     'outcomes': digest.hexdigest(), 'planner': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    with args.output.open('x') as stream:
        stream.write(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result['selection'], indent=2))
