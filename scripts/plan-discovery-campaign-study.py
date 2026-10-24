#!/usr/bin/env python3
"""Freeze a generic coverage comparison from already prepared observations.

The same declared methods apply to every group. Only observation timestamps,
sector identities and search budgets select groups; scoring labels are omitted
from every emitted search manifest. This development planner neither downloads
data nor claims to be an independently validated production policy.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def write_frozen(path, value):
    content = json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + '\n'
    if path.exists():
        if path.read_text() != content:
            raise ValueError('Frozen plan changed; choose a new output directory: ' + str(path))
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def build_plan(datasets, output, profiles):
    import numpy as np
    from app.discovery.campaigns import plan_campaigns

    tasks, coverage, identities = [], [], []
    names = [d['name'] for d in datasets]
    if len(set(names)) != len(names) or any(not n or not all(c.isalnum() or c in '-_' for c in n) for n in names):
        raise ValueError('Datasets need distinct simple names.')
    if not profiles or len(set(profiles)) != len(profiles):
        raise ValueError('Declare each comparison profile exactly once.')
    for dataset in datasets:
        manifest_path, upstream = Path(dataset['manifest']), Path(dataset['upstream'])
        manifest = read(manifest_path)
        seen = set()
        identities.append({'name': dataset['name'], 'manifest_sha256': digest(manifest_path)})
        for case in manifest['cases']:
            tic = case['tic']
            if not isinstance(tic, str) or not tic.isdigit() or tic in seen or case['partition'] != 'development':
                raise ValueError('Expected unique development TIC identities.')
            seen.add(tic)
            options = {k: case['search_options'][k] for k in ('period_min', 'period_max', 'trend_days', 'mask_known')}
            if options['mask_known']:
                raise ValueError('Blind comparison cannot mask catalog timings.')
            folder = upstream / 'cases' / tic
            metadata_path, arrays_path = folder / 'input-curves.json', folder / 'input-curves.npz'
            prepared = read(metadata_path)
            if (prepared['tic'] != tic or prepared['partition'] != 'development'
                    or prepared['state'] not in ('prepared', 'prepared_partial')
                    or digest(arrays_path) != prepared['arrays_sha256']):
                raise ValueError('Prepared inputs are incomplete, changed, or belong to another target.')
            with np.load(arrays_path, allow_pickle=False) as arrays:
                if arrays['columns'].tolist() != ['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector']:
                    raise ValueError('Unsupported prepared observation schema.')
                # Do not inspect flux, uncertainties, candidates or reference
                # timings when deciding which observations to search together.
                rows = arrays['rows']
                times, sectors = rows[:, 0], rows[:, 4]
            curves = [{'time': times[sectors == s], 'sector': sectors[sectors == s]}
                      for s in np.unique(sectors)]
            products = [i['product'] for i in prepared['inputs']]
            if set(int(p['sequence_number']) for p in products) != set(np.unique(sectors)):
                raise ValueError('Prepared observation identities disagree with their products.')
            plan = plan_campaigns(curves, options)
            coverage.append({'dataset': dataset['name'], 'tic': tic, 'plan': plan,
                             'input_arrays_sha256': prepared['arrays_sha256'],
                             'input_metadata_sha256': digest(metadata_path),
                             'input_failures': prepared.get('input_failures', [])})
            for group in plan['groups']:
                if not group['within_search_budget']:
                    continue  # Explicit unsearchable group remains in coverage.
                name = dataset['name'] + '-' + tic + '-' + group['key']
                path = output / 'manifests' / (name + '.json')
                blind_case = {'tic': tic, 'partition': 'development', 'search_options': options,
                              'products': products, 'study_sectors': group['sectors'],
                              'coverage_selection': {'planner': plan['version'], 'group': group}}
                write_frozen(path, {'scope': __doc__, 'cases': [blind_case]})
                tasks.append({'name': name, 'manifest': str(path), 'manifest_sha256': digest(path),
                              'profiles': profiles, 'upstream': str(upstream),
                              'output': str(output / 'searches' / name)})
    return {'scope': __doc__, 'profiles': profiles, 'datasets': identities, 'tasks': tasks, 'coverage': coverage}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('datasets', 'source', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--profiles', nargs='+', default=[
        'original-deep', 'fixed-biweight-quarter-day', 'fixed-biweight-one-day'])
    args = parser.parse_args()
    sys.path.insert(0, str(args.source / 'services/worker'))
    result = build_plan(read(args.datasets)['datasets'], args.output.resolve(), args.profiles)
    result['planner_sha256'] = digest(__file__)
    result['campaign_source_sha256'] = digest(args.source / 'services/worker/app/discovery/campaigns.py')
    result['budget_source_sha256'] = digest(args.source / 'services/worker/app/discovery/science.py')
    write_frozen(args.output / 'plan.json', result)
    print(json.dumps({'tasks': len(result['tasks']), 'datasets': len(result['datasets']),
                      'hosts': len(result['coverage']),
                      'unsearchable_sectors': sum(len(c['plan']['unsearchable_sectors']) for c in result['coverage'])}))


if __name__ == '__main__':
    main()
