#!/usr/bin/env python3
"""Export completed blind follow-up measurements to the native classifier.

Each export is an immutable snapshot. Pending, failed and partial seeds remain
explicit, and supply no negative evidence. Every completed measured alternative
is preserved, independent of its flux verdict or catalogue match. The released
classifier's source and parameter limits remain unchanged.
"""
import argparse
from collections import Counter
import hashlib
import importlib.util
import json
from pathlib import Path


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    loaded = importlib.util.module_from_spec(spec); spec.loader.exec_module(loaded)
    return loaded


exporter = module('raven_export', 'export-discovery-raven.py')
runner = module('seeded_runner', 'run-discovery-seeded-coverage.py')
read, sha, require = exporter.read, exporter.sha, exporter.require


def build(run, case_key, fits_dir):
    run, fits_dir = Path(run), Path(fits_dir)
    protocol = read(run / 'protocol.json'); protocol_sha = sha(run / 'protocol.json')
    require(sha(Path(runner.__file__)) == protocol['script_sha256'], 'Changed seed checkpoint contract.')
    source_root = Path(protocol['source'])
    require(bool(protocol['source_files']) and all(sha(source_root / p) == expected
            for p, expected in protocol['source_files'].items()), 'Changed frozen scientific source.')
    cases = [c for c in protocol['cases'] if c['key'] == case_key]
    require(len(cases) == 1, 'Expected one frozen extraction case.')
    case = cases[0]; folder = run / 'cases' / case_key
    require(read(folder / 'input.json') == case, 'Changed frozen extraction case.')
    require(sha(case['manifest']) == case['manifest_sha256'], 'Changed expanded input manifest.')
    description = read(case['manifest'])
    require(description['tic'] == case['tic'] and description['partition'] == case['partition']
            and description['options']['mask_known'] is False, 'Changed blind input identity.')
    prepared = Path(case['prepared']); metadata = read(prepared / 'input-curves.json')
    require(sha(prepared / 'input-curves.json') == case['metadata_sha256']
            and sha(prepared / 'input-curves.npz') == case['input_sha256'] == metadata['arrays_sha256'],
            'Changed follow-up photons.')
    require(metadata['tic'] == case['tic'] and metadata['partition'] == case['partition'],
            'Wrong follow-up target or partition.')
    fingerprints = {folder / 'input.json': sha(folder / 'input.json'),
                    Path(case['manifest']): case['manifest_sha256'],
                    prepared / 'input-curves.json': case['metadata_sha256'],
                    prepared / 'input-curves.npz': case['input_sha256']}
    by_sector = {}
    for item in metadata['inputs']:
        sector = item['metadata']['sector']
        require(exporter.finite(sector) and sector > 0 and int(sector) == sector and sector not in by_sector,
                'Invalid or duplicated source sectors.')
        require(item['sha256'] == item['metadata']['sha256'], 'Conflicting source FITS hashes.')
        by_sector[int(sector)] = item
    sectors = sorted(case['sectors'])
    require(sectors and len(sectors) == len(set(sectors)) and set(sectors) == set(by_sector),
            'Follow-up coverage differs from original source products.')
    inputs = [by_sector[s] for s in sectors]
    domain = all(i['metadata']['pipeline'] == 'TESS-SPOC' for i in inputs) and max(sectors) <= 55
    source = {'kind': 'blind_seeded_coverage', 'search': str(run.resolve()),
              'protocol_sha256': protocol_sha, 'case': case_key,
              'manifest': str(Path(case['manifest']).resolve()), 'manifest_sha256': case['manifest_sha256'],
              'arrays_sha256': case['input_sha256'], 'metadata_sha256': case['metadata_sha256'],
              'seed_snapshots': {}, 'exporter_sha256': sha(__file__),
              'scope': 'Completed seed checkpoints only. Native classifier performs its own released processing on the exact source FITS; its flux is not the search detrending.'}
    group_id = hashlib.sha256(json.dumps([case['extraction'], sectors]).encode()).hexdigest()
    group = {'schema': 1, 'tic': case['tic'], 'proposal_origin': 'blind_search',
             'extraction': case['extraction'], 'sectors': sectors, 'source': source,
             'domain': 'supported' if domain else 'unsupported_source_products',
             'candidates': [], 'unassessable_hypotheses': [], 'lightcurves': [], 'source_products': []}
    for sector, item in zip(sectors, inputs):
        product = {'sector': sector, 'uri': item['product']['dataURL'], 'sha256': item['sha256']}
        group['source_products'].append(product)
        if domain:
            name = f'hlsp_tess-spoc_tess_phot_{int(case["tic"]):016}-s{sector:04}_tess_v1_lc.fits'
            require(item['product']['dataURL'].rsplit('/', 1)[-1] == name,
                    'Unexpected native source product identity.')
            group['lightcurves'].append({'path': str((fits_dir / name).resolve()), 'sha256': item['sha256']})
    methods, snapshots = [], {}
    for number in range(len(case['seeds'])):
        path = folder / f'seed-{number:03}.json'
        payload = runner.saved_seed(path, case, number)
        state = payload['state'] if payload is not None else 'unvisited'
        require(state in ('unvisited', 'running', 'failed', 'complete'), 'Unknown seed checkpoint state.')
        method = {'seed_number': number, 'state': state, 'hypotheses': []}
        methods.append(method)
        if state != 'complete':
            continue
        content_sha = runner.seed_digest(payload)
        source['seed_snapshots'][str(number)] = content_sha
        snapshots[number] = content_sha
        identity = hashlib.sha256(json.dumps([protocol_sha, case_key, number, content_sha]).encode()).hexdigest()
        method.update(id=identity, sha256=content_sha,
                      cadence_identity=payload['cadence_identity'])
        record = {'profile': 'blind-seeded-coverage-1', 'extraction': case['extraction'],
                  'sectors': sectors, 'result': {'candidates': payload['candidates']}}
        for candidate, _ in exporter.measured_variants(record, identity, content_sha, family='seeded'):
            try:
                validation = exporter.validate_manifest({'schema': 1, 'tic': case['tic'],
                    'proposal_origin': 'blind_search', 'candidates': [candidate]})[0]
            except (ValueError, TypeError) as error:
                state, reason = 'unassessable_input', str(error)
                group['unassessable_hypotheses'].append({**candidate, 'state': state, 'reason': reason})
            else:
                state = validation['state'] if domain else 'unsupported_source_products'
                reason = validation['reason'] if domain else 'Requires released-domain TESS-SPOC sectors 1–55'
                group['candidates'].append(candidate)
            method['hypotheses'].append({'id': candidate['id'], 'state': state, 'reason': reason})
    require(sha(run / 'protocol.json') == protocol_sha, 'Frozen protocol changed during export.')
    require(all(sha(path) == expected for path, expected in fingerprints.items()),
            'Follow-up input evidence changed during export.')
    for number, expected in snapshots.items():
        require(runner.seed_digest(runner.saved_seed(folder / f'seed-{number:03}.json', case, number)) == expected,
                'Completed seed changed during export.')
    counts = Counter(h['state'] for method in methods for h in method['hypotheses'])
    plan = {'schema': 1, 'tic': case['tic'], 'partition': case['partition'], 'source': source,
            'scope': __doc__, 'methods': methods, 'seed_states': dict(Counter(m['state'] for m in methods)),
            'hypothesis_counts': dict(counts), 'groups': [], 'input_failures': case.get('input_failures', []),
            'all_seeds_complete': all(m['state'] == 'complete' for m in methods)}
    return plan, {group_id: group}


def export(run, case_key, fits_dir, output):
    plan, groups = build(run, case_key, fits_dir)
    return exporter.publish(plan, groups, output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('run', 'fits-dir', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--case', required=True)
    args = parser.parse_args()
    plan, readiness = export(args.run, args.case, args.fits_dir, args.output)
    print(json.dumps({'seeds': plan['seed_states'], 'hypotheses': plan['hypothesis_counts'],
                      'native_readiness': readiness['groups']}, indent=2))
