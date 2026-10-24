#!/usr/bin/env python3
"""Reuse saved blind fits and recheck flux without repeating timing/flux fits.

Search profiles are replayed only to reconstruct filtered photons. Their exact
array hashes and original proposals must match the previous completed run before
any fitted-hypothesis vetting is permitted. Original results remain untouched.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time


def run(manifest_path, source, prior, output, *, include_original=False, method_ids=None, weak_short_circuit=False):
    import fcntl
    import numpy as np
    from app.discovery.pipeline import iter_search
    from app.discovery.search_profiles import PRESERVATION_PROFILES
    from app.discovery.fitted_vetting import vet_fitted_hypotheses
    from app.discovery.reports import json_numbers, vet_candidate
    if weak_short_circuit:
        from app.discovery.screening_execution import vet_candidate, vet_fitted_hypotheses
    from copy import deepcopy

    spec = importlib.util.spec_from_file_location('pipeline_cli', source / 'scripts/run-discovery-pipeline.py')
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    read, save, digest = cli.read, cli.save, cli.digest
    previous = read(prior / 'settings.json')
    complete = read(prior / 'complete.json')
    if (complete['settings_sha256'] != digest(prior / 'settings.json')
            or complete['index_sha256'] != digest(prior / 'index.json')
            or previous['manifest_sha256'] != digest(manifest_path)
            or (not previous['vet'] and not include_original) or not previous['refine']):
        raise ValueError('Previous frozen run is incomplete or has changed inputs.')
    # New analysis may add a module, but cannot change existing science while
    # claiming to replay its photons and reuse its fitted measurements.
    if any(digest(source / name) != sha for name, sha in previous['source'].items()):
        raise ValueError('Previous scientific source changed; fit reuse is invalid.')
    prior_index = read(prior / 'index.json')
    selected = set(prior_index) if method_ids is None else set(method_ids)
    if not selected or not selected <= set(prior_index) or (method_ids is not None and len(selected) != len(method_ids)):
        raise ValueError('Declare distinct existing methods to recheck.')
    old_records = {}
    for identity, entry in prior_index.items():
        path = prior / 'methods' / (identity + '.json')
        if digest(path) != entry['sha256']:
            raise ValueError('Previous method changed.')
        old_records[identity] = read(path)
    from importlib.metadata import version, PackageNotFoundError
    for name, expected in previous['dependencies'].items():
        try:
            actual = version(name)
        except PackageNotFoundError:
            actual = 'absent'
        if actual != expected:
            raise ValueError('Previous numerical dependency changed: ' + name)
    manifest = read(manifest_path)
    extractions = {}
    for item in manifest['extractions']:
        folder, name = Path(item['prepared']), item['name']
        metadata = read(folder / 'input-curves.json')
        if (digest(folder / 'input-curves.json') != previous['inputs'][name]['metadata_sha256']
                or digest(folder / 'input-curves.npz') != previous['inputs'][name]['arrays_sha256']):
            raise ValueError('Prepared photons changed.')
        with np.load(folder / 'input-curves.npz', allow_pickle=False) as archive:
            rows = archive['rows']
        details = {int(i['metadata']['sector']): i['metadata'] for i in metadata['inputs']}
        extractions[name] = [dict(time=rows[rows[:, 4] == s, 0], raw=rows[rows[:, 4] == s, 1],
                                  flux=rows[rows[:, 4] == s, 2], error=rows[rows[:, 4] == s, 3],
                                  sector=rows[rows[:, 4] == s, 4], metadata=details[s]) for s in details]
    output.mkdir(parents=True, exist_ok=True)
    lock = (output / '.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    settings = {'previous_complete_sha256': digest(prior / 'complete.json'),
                'previous_index_sha256': digest(prior / 'index.json'),
                'script_sha256': digest(__file__), 'manifest_sha256': digest(manifest_path),
                'new_module_sha256': digest(source / 'services/worker/app/discovery/fitted_vetting.py'),
                'include_original': include_original, 'selected_methods': sorted(selected),
                'weak_short_circuit': weak_short_circuit,
                'screening_module_sha256': digest(source / 'services/worker/app/discovery/screening_execution.py') if weak_short_circuit else None}
    if (output / 'settings.json').exists() and read(output / 'settings.json') != settings:
        raise ValueError('Frozen recheck changed; use another output directory.')
    save(output / 'settings.json', settings)
    index = read(output / 'index.json') if (output / 'index.json').exists() else {}
    for identity, entry in index.items():
        if digest(output / 'methods' / (identity + '.json')) != entry['sha256']:
            raise ValueError('A completed recheck artifact changed.')
    if (output / 'complete.json').exists():
        completed = read(output / 'complete.json')
        if (completed['index_sha256'] != digest(output / 'index.json')
                or completed['settings_sha256'] != digest(output / 'settings.json')):
            raise ValueError('Completed recheck index changed.')
        return completed
    started = time.monotonic()
    def restored(extraction, group, profiles):
        # Validated prior proposals suffice for dependencies such as SHO's
        # blind mask. Rebuild photons only for unfinished selected methods.
        values = {}
        for profile in profiles:
            identity = cli.key(extraction, group['key'], profile)
            old = old_records.get(identity)
            if (old and (identity not in selected or identity in index)
                    and old['state'] in ('complete', 'not_applicable')):
                values[profile] = old['result']
        return values
    for record in iter_search(extractions, {'signals': [], 'checks': []}, manifest['options'],
            reference_extraction=manifest['reference_extraction'], reference_sectors=manifest['reference_sectors'],
            profiles=manifest.get('profiles', PRESERVATION_PROFILES), restored=restored):
        if record['kind'] == 'plan':
            continue
        identity = cli.key(record['extraction'], record['group'], record.get('profile'))
        if identity not in prior_index:
            raise ValueError('Replay produced an unexpected method.')
        if identity not in selected:
            continue
        path = prior / 'methods' / (identity + '.json')
        if digest(path) != prior_index[identity]['sha256']:
            raise ValueError('Previous method changed.')
        if identity in index:
            continue
        old = read(path)
        result = record.get('result', {})
        if record['state'] != old['state']:
            raise ValueError('Replay method state differs from original.')
        value = {'extraction': record['extraction'], 'group': record['group'], 'profile': record.get('profile'),
                 'previous_method_sha256': prior_index[identity]['sha256'], 'state': 'not_evaluated'}
        if 'csv_data' in result:
            values = result['csv_data']
            rows = np.asarray(values if isinstance(values, np.ndarray) else list(values), dtype=float)
            cadence_identity = {'shape': list(rows.shape), 'dtype': rows.dtype.str,
                               'sha256': hashlib.sha256(np.ascontiguousarray(rows).tobytes()).hexdigest()}
            if cadence_identity != old['result']['cadence_identity']:
                raise ValueError('Replayed filtered photons do not match original.')
            candidates = deepcopy(old['result']['candidates'])
            original = [{k: v for k, v in c.items() if k not in ('vetting', 'analysis_lane')} for c in candidates]
            if original != json_numbers(result['candidates']):
                raise ValueError('Replayed hypotheses differ from original.')
            context = {'tic': manifest['tic'], 'star': manifest.get('star', {}),
                       'stellar_source': manifest.get('stellar_source', 'MAST TIC')}
            named = np.rec.fromarrays(rows.T, names=result['columns'])
            if include_original:
                if record['profile'] == 'baseline-reference':
                    for candidate in candidates:
                        candidate['analysis_lane'] = 'baseline'
                for candidate in candidates:
                    vet_candidate(named, candidate, {**context, 'candidates': candidates})
                value['original_candidates'] = candidates
            evaluations = vet_fitted_hypotheses(named, candidates, old['result']['timing_fits'], context)
            value.update(state='complete', cadence_identity=cadence_identity, fitted_flux_vetting=evaluations)
            del named, rows, values
        destination = output / 'methods' / (identity + '.json')
        save(destination, json_numbers(value))
        index[identity] = {'sha256': digest(destination), 'state': value['state']}
        save(output / 'index.json', index)
        print(json.dumps({'profile': record.get('profile'), 'state': value['state']}), flush=True)
    if set(index) != selected:
        raise ValueError('Replay did not cover every previous method.')
    if settings['script_sha256'] != digest(__file__) or settings['new_module_sha256'] != digest(source / 'services/worker/app/discovery/fitted_vetting.py'):
        raise ValueError('Recheck implementation changed during execution.')
    if weak_short_circuit and settings['screening_module_sha256'] != digest(source / 'services/worker/app/discovery/screening_execution.py'):
        raise ValueError('Screening execution changed during replay.')
    if any(digest(source / name) != sha for name, sha in previous['source'].items()):
        raise ValueError('Scientific source changed during replay.')
    value = {'state': 'complete', 'methods': len(index), 'seconds': time.monotonic() - started,
             'settings_sha256': digest(output / 'settings.json'), 'index_sha256': digest(output / 'index.json')}
    save(output / 'complete.json', value)
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('manifest', 'source', 'prior', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--include-original', action='store_true',
                        help='Run complete original flux checks as well; permits a search-only prior run.')
    parser.add_argument('--method-ids', nargs='+',
                        help='Recheck only these declared method IDs; preserves exact evidence for independent parallel jobs.')
    parser.add_argument('--weak-short-circuit', action='store_true',
                        help='Defer remaining diagnostics after a proven native weak-check failure; retain every hypothesis.')
    args = parser.parse_args()
    for name in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'MKL_NUM_THREADS', 'NUMBA_NUM_THREADS'):
        os.environ[name] = '1'
    os.environ.update(EXOPLANET_WORLD_WORK_ROOT=str(args.output / 'runtime'), EXOPLANET_WORLD_DISCOVERY_BLS_BACKEND='cpu')
    sys.path.insert(0, str(args.source / 'services/worker'))
    print(json.dumps(run(args.manifest, args.source, args.prior, args.output,
                         include_original=args.include_original, method_ids=args.method_ids,
                         weak_short_circuit=args.weak_short_circuit)), flush=True)


if __name__ == '__main__':
    main()
