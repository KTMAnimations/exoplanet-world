#!/usr/bin/env python3
"""Development-only sensitivity audit; never rewrites frozen labels or predictions.

Compare TOI timing with one NASA PS default solution per confirmed planet.
Identity uses TIC and a unique period within 1%, never recovered candidate timing.
Keep original durations and eligibility fixed to isolate period/epoch sensitivity.
"""
import argparse
import copy
import hashlib
import importlib.util
import json
import math
from pathlib import Path

spec = importlib.util.spec_from_file_location('stage_audit', Path(__file__).with_name('audit-discovery-development.py'))
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)


def finite(value):
    return isinstance(value, (float, int)) and math.isfinite(value)


def compare(rows, predictions, published):
    original = stage.audit(rows, predictions)  # Validates development-only identities and coverage.
    if any(row.get('default_flag') != 1 for row in published):
        raise ValueError('Use only NASA PS default solutions, selected independently of search outputs')
    identities = [(row.get('tic_id'), row.get('pl_name')) for row in published]
    if len(set(identities)) != len(identities):
        raise ValueError('Duplicate default planet identity')
    changed = copy.deepcopy(rows)
    records = []
    for row in changed:
        if row['kind'] != 'catalog':
            continue
        for score in row.get('scores', []):
            truth = score['truth']
            if truth.get('label') != 1 or not score['common_search_scope']:
                continue
            matches = [p for p in published
                       if str(p.get('tic_id', '')).removeprefix('TIC').strip() == row['tic']
                       and finite(p.get('pl_orbper')) and p['pl_orbper'] > 0
                       and abs(p['pl_orbper'] / truth['period_days'] - 1) <= .01]
            entry = {'case': row['id'], 'truth': copy.deepcopy(truth)}
            if len(matches) != 1:
                entry['state'] = 'ambiguous' if matches else 'no_published_identity'
            elif not finite(matches[0].get('pl_tranmid')) or matches[0]['pl_tranmid'] < 2400000:
                entry['state'] = 'missing_published_epoch'
            else:
                source = matches[0]
                entry.update(state='compared', source=source)
                truth.update(period_days=source['pl_orbper'], epoch_btjd=source['pl_tranmid'] - 2457000)
                entry['comparison_truth'] = copy.deepcopy(truth)
                def ranks(t):
                    return [c['rank'] for c in row.get('candidates', []) if stage.matches(c['joint_assessment'], t)]
                entry.update(original_matching_ranks=ranks(entry['truth']), published_matching_ranks=ranks(truth))
            records.append(entry)
    revised = stage.audit(changed, predictions)
    return {'scope': 'Development label-sensitivity diagnostic only; not a new independent accuracy estimate or detection improvement',
            'policy': 'PS default_flag=1; unique TIC + period within 1%; no aliases; original duration and eligibility preserved; unresolved references unchanged',
            'original_groups': original['groups'], 'published_timing_groups': revised['groups'], 'references': records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('pool', 'predictions', 'published', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    inputs = {key: getattr(args, key).read_bytes() for key in ('pool', 'predictions', 'published')}
    result = compare(*(json.loads(inputs[key]) for key in ('pool', 'predictions', 'published')))
    result['sha256'] = {key: hashlib.sha256(value).hexdigest() for key, value in inputs.items()}
    result['sha256']['auditor'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({key: result[key] for key in ('original_groups', 'published_timing_groups')}, indent=2))


if __name__ == '__main__':
    main()
