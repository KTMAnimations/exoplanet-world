"""Join native model evidence to exact seeded measurements, never just a TIC.

Labels are deliberately absent. Incomplete, unsupported and missing assessments
remain separate from negative evidence. One predeclared assessment may own each
hypothesis; alternative runs cannot silently supply their maximum score.
"""
from collections import Counter
import fcntl
import importlib.util
import math
from pathlib import Path
import sys

from discovery_raven_inputs import (FEATURE_DOMAIN_POLICY, REVISION, validate_lightcurves,
                                    validate_manifest, verify_release)


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec); spec.loader.exec_module(value)
    return value


adapter = module('seeded_assessment_exporter', Path(__file__).with_name('export-discovery-seeded-raven.py'))
read, sha, require = adapter.read, adapter.sha, adapter.require


def native_result(manifest_path, results, *, group, source, release_source,
                  release_receipts, expected_packages):
    """Read complete or terminal-failed native work under the writer's lock."""
    manifest_path, results = Path(manifest_path), Path(results)
    manifest = read(manifest_path)
    for field in ('schema', 'tic', 'proposal_origin', 'extraction', 'sectors', 'source',
                  'source_products', 'lightcurves', 'domain'):
        require(manifest.get(field) == group.get(field), 'Native assessment belongs to another source campaign.')
    require(group['domain'] == 'supported', 'Native inference cannot override unsupported source products.')
    declared = {c['id']: c for c in group['candidates']}
    require(all(c == declared.get(c['id']) for c in manifest['candidates']),
            'Native assessment changed an exported measurement.')
    inputs = validate_manifest(manifest)
    validate_lightcurves(manifest)
    with (results / '.lock').open('r') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('Native assessment writer is still active.') from error
        status = read(results / 'status.json'); settings = read(results / 'settings.json')
        require(status['state'] in ('complete', 'failed') and isinstance(status.get('finished_at'), (float, int))
                and math.isfinite(status['finished_at']), 'Native assessment is not terminal.')
        require(status['settings_sha256'] == sha(results / 'settings.json')
                and settings['manifest_sha256'] == sha(manifest_path), 'Changed native assessment identity.')
        require(settings['release_revision'] == REVISION and settings['proposal_origin'] == 'blind_search'
                and settings['proposal_processing'] == 'independent' and settings['mask_multi'] is False
                and settings['skip_per_correction'] is True and settings['seed'] == 0
                and settings['classifiers'] == ['GP', 'XGB'] and settings['threshold'] is None
                and settings['feature_domain_policy'] == FEATURE_DOMAIN_POLICY,
                'Native assessment used different scientific processing.')
        require(settings['packages'] == expected_packages, 'Native numerical environment differs from its declaration.')
        expected_runner = {'run-discovery-raven.py', 'discovery_raven_inputs.py', 'discovery_raven_compat.py'}
        if settings['cache_models']: expected_runner.add('discovery_raven_models.py')
        require(set(settings['runner']) == expected_runner and all(sha(source / 'scripts' / p) == v
                for p, v in settings['runner'].items()), 'Native runner differs from frozen source.')
        assets = verify_release(release_source, release_receipts)
        require(settings['release_files'] == assets, 'Native assessment used different release assets.')
        lightcurves = validate_lightcurves(manifest)
        require(settings['lightcurves'] == lightcurves, 'Native assessment used other FITS observations.')
        attempt = results / 'attempts' / status['attempt']
        require(attempt.resolve().is_relative_to((results / 'attempts').resolve()), 'Invalid native attempt path.')
        require(read(attempt / 'result.json') == status, 'Native terminal status differs from its saved attempt.')
        receipt_path = results / 'complete.json'
        if status['state'] == 'complete':
            receipt = read(receipt_path)
            require(receipt['settings_sha256'] == sha(results / 'settings.json') and all(
                sha(results / path) == expected for path, expected in receipt['artifacts'].items()),
                'Completed native assessment evidence changed.')
        else:
            require(not receipt_path.exists(), 'Failed native assessment has a conflicting completion receipt.')
        values = status['candidates']
        require(len(values) == len(inputs) and {v['id'] for v in values} == {v['id'] for v in inputs},
                'Missing or duplicated native assessment identities.')
        require(status['state'] != 'complete' or all(v['state'] != 'incomplete' for v in values),
                'Complete native receipt contains incomplete candidates.')
        by_id = {v['id']: v for v in inputs}
        for value in values:
            expected = by_id[value['id']]
            require(all(value[k] == expected[k] for k in ('native_candidate', 'per', 't0', 'tdur', 'depth')),
                    'Native assessment ephemeris differs from exported input.')
            require(value['state'] in ('assessed', 'unsupported', 'incomplete'), 'Unfinished native candidate.')
            if expected['state'] == 'unsupported':
                require(value['state'] == 'unsupported' and value['reason'] == expected['reason'],
                        'Native assessment bypassed its parameter domain.')
            if value['state'] == 'assessed' or (value['state'] == 'unsupported' and expected['state'] != 'unsupported'):
                domain = value.get('model_domain', {})
                radius = domain.get('implied_radius_earth')
                measured = (isinstance(radius, (float, int)) and not isinstance(radius, bool)
                            and math.isfinite(radius) and radius > 0)
                supported = measured and 1 <= radius <= 16
                require(domain.get('policy') == FEATURE_DOMAIN_POLICY
                        and domain.get('training_radius_earth') == [1, 16]
                        and measured and domain.get('supported') == supported,
                        'Native assessment lacks valid fitted-feature evidence.')
                require((value['state'] == 'assessed' and supported) or
                        (value['state'] == 'unsupported' and not supported
                         and value['reason'] == 'radius_outside_released_model_training_domain'),
                        'Native assessment bypassed its fitted-feature domain.')
        # Failed native attempts still contain valid completed candidates. Hash
        # their terminal evidence now; missing candidates remain incomplete.
        paths = [results / 'settings.json', results / 'status.json', attempt / 'result.json', manifest_path]
        if receipt_path.exists(): paths.append(receipt_path)
        fingerprints = {str(p.resolve()): sha(p) for p in paths}
        return values, {'terminal_state': status['state'], 'fingerprints': fingerprints}


def join(run, export_root, native, *, release_source, release_receipts, expected_packages):
    """Combine only the exported snapshot, preserving the original decisions."""
    run, export_root = Path(run), Path(export_root)
    plan = read(export_root / 'plan.json'); protocol = read(run / 'protocol.json')
    require(plan['source']['protocol_sha256'] == sha(run / 'protocol.json'), 'Export belongs to another frozen run.')
    source = Path(protocol['source'])
    require(all(sha(source / p) == v for p, v in protocol['source_files'].items()), 'Changed frozen policy source.')
    case, = [c for c in protocol['cases'] if c['key'] == plan['source']['case']]
    groups = {}
    for entry in plan['groups']:
        path = Path(entry['manifest'])
        require(sha(path) == entry['sha256'], 'Exported native manifest changed.')
        group = read(path); require(group['source'] == plan['source'], 'Export group belongs to another snapshot.')
        groups[entry['id']] = group
    # Reconstruct current complete measurements, then select exactly the earlier
    # immutable snapshot. Newly completed seeds cannot alter this snapshot.
    directories = {Path(i['path']).parent for g in groups.values() for i in g['lightcurves']}
    require(len(directories) <= 1, 'Export uses different FITS directories.')
    _, current_groups = adapter.build(run, case['key'], next(iter(directories), Path('/unused')))
    for identity, group in groups.items():
        expected = current_groups[identity]
        old_ids = {c['id'] for c in group['candidates'] + group['unassessable_hypotheses']}
        expected = {**expected, 'source': {**expected['source'], 'seed_snapshots': plan['source']['seed_snapshots']},
                    'candidates': [c for c in expected['candidates'] if c['id'] in old_ids],
                    'unassessable_hypotheses': [c for c in expected['unassessable_hypotheses'] if c['id'] in old_ids]}
        require(group == expected, 'Exported snapshot changed its measurements or source provenance.')
    assessed, receipts = {}, []
    for item in native:
        require(item['group'] in groups, 'Native result names an unexported group.')
        values, receipt = native_result(item['manifest'], item['results'], group=groups[item['group']],
            source=source, release_source=Path(release_source), release_receipts=release_receipts,
            expected_packages=expected_packages)
        require(not set(assessed) & {v['id'] for v in values}, 'More than one native assessment for a hypothesis.')
        assessed.update({v['id']: v for v in values}); receipts.append(receipt)
    sys.path.insert(0, str(source / 'services/worker'))
    policy = module('seeded_join_policy', source / 'services/worker/app/discovery/screening_policy.py')
    methods = {m['id']: m for m in plan['methods'] if m['state'] == 'complete'}
    rows = []
    for group in groups.values():
        for candidate in group['candidates'] + group['unassessable_hypotheses']:
            method = methods[candidate['provenance']['method']]; number = method['seed_number']
            payload = adapter.runner.saved_seed(run / 'cases' / case['key'] / f'seed-{number:03}.json', case, number)
            require(adapter.runner.seed_digest(payload) == method['sha256'], 'Changed source seed checkpoint.')
            original, = [c for c in payload['candidates'] if c['rank'] == candidate['provenance']['rank']]
            before = policy.decide(original['vetting'], {'state': 'pending'})
            require(original['decision'] == before, 'Original seed decision differs from the frozen policy.')
            if group['domain'] != 'supported':
                default = {'state': 'unsupported', 'reason': 'unsupported_source_products'}
            elif candidate.get('state') == 'unassessable_input':
                default = {'state': 'incomplete', 'reason': 'unassessable_input'}
            else:
                check = validate_manifest({'schema': 1, 'tic': case['tic'],
                    'proposal_origin': 'blind_search', 'candidates': [candidate]})[0]
                default = {'state': check['state'], 'reason': check['reason'] or 'no_native_assessment'}
            assessment = assessed.get(candidate['id'], default)
            decision = policy.decide(original['vetting'], {'state': assessment['state'], 'result': assessment.get('result')})
            rows.append({'id': candidate['id'], 'case': case['key'], 'seed_number': number,
                         'rank': original['rank'], 'ephemeris': {k: original[k] for k in
                          ('period_days', 'epoch_btjd', 'duration_hours', 'depth_ppm')},
                         'before_model': before, 'decision': decision, 'model_reason': assessment.get('reason')})
    return {'scope': __doc__, 'protocol_sha256': sha(run / 'protocol.json'),
            'export_plan_sha256': sha(export_root / 'plan.json'), 'policy_version': policy.VERSION,
            'seed_states': plan['seed_states'], 'native_receipts': receipts,
            'model_states': dict(Counter(r['decision']['model_state'] for r in rows)),
            'priorities': dict(Counter(r['decision']['priority'] for r in rows)), 'hypotheses': rows}


if __name__ == '__main__':
    import argparse
    import json
    from discovery_raven_inputs import save
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ledger', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(); ledger = read(args.ledger)
    result = join(ledger['run'], ledger['export'], ledger['native'], release_source=ledger['release_source'],
                  release_receipts=ledger['release_receipts'], expected_packages=ledger['expected_packages'])
    result.update(ledger_sha256=sha(args.ledger), joiner_sha256=sha(__file__))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        require(read(args.output) == result, 'Assessment snapshot changed; choose a new output path.')
    else:
        save(args.output, result)
    print(json.dumps({k: result[k] for k in ('model_states', 'priorities', 'seed_states')}, indent=2))
