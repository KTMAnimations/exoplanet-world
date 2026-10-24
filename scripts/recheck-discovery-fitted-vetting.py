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


def prior_evidence(prior, read, digest, partial_outcome=None):
    """Hold a shared lock while inspecting a terminal, incomplete source run."""
    import fcntl
    guard = None
    evidence = {'previous_state': 'complete', 'previous_complete_sha256': None,
                'previous_index_sha256': digest(prior / 'index.json'),
                'previous_settings_sha256': digest(prior / 'settings.json')}
    if partial_outcome is None:
        if not (prior / 'complete.json').exists():
            raise ValueError('Incomplete source requires an explicit terminal outcome for partial rechecking.')
        complete = read(prior / 'complete.json')
        if (complete['settings_sha256'] != evidence['previous_settings_sha256']
                or complete['index_sha256'] != evidence['previous_index_sha256']):
            raise ValueError('Previous completed run changed.')
        evidence['previous_complete_sha256'] = digest(prior / 'complete.json')
    else:
        guard = (prior / '.lock').open('a')
        try:
            fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
            if (prior / 'complete.json').exists():
                raise ValueError('The source is complete; do not label it as partial.')
            terminal = read(partial_outcome)
            if terminal.get('state') not in ('timeout', 'failed'):
                raise ValueError('Partial rechecking requires a recorded terminal timeout or failure.')
            # Re-read identities after acquiring the lock. A live writer cannot
            # change the available subset while these checks are in progress.
            evidence.update(previous_state='partial', previous_index_sha256=digest(prior / 'index.json'),
                            previous_settings_sha256=digest(prior / 'settings.json'),
                            terminal_outcome_path=str(partial_outcome.resolve()),
                            terminal_outcome_sha256=digest(partial_outcome),
                            terminal_state=terminal['state'])
        except BaseException:
            guard.close()
            raise
    return evidence, guard


def run(manifest_path, source, prior, output, *, include_original=False, method_ids=None, weak_short_circuit=False,
        partial_outcome=None, reuse_photometry=False):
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
    evidence, prior_guard = prior_evidence(prior, read, digest, partial_outcome)
    previous = read(prior / 'settings.json')
    if (previous['manifest_sha256'] != digest(manifest_path)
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
    settings = {**evidence,
                'script_sha256': digest(__file__), 'manifest_sha256': digest(manifest_path),
                'new_module_sha256': digest(source / 'services/worker/app/discovery/fitted_vetting.py'),
                'include_original': include_original, 'selected_methods': sorted(selected),
                'weak_short_circuit': weak_short_circuit,
                'screening_module_sha256': digest(source / 'services/worker/app/discovery/screening_execution.py') if weak_short_circuit else None}
    if reuse_photometry:
        import discovery_photometry_replay
        settings['photometry_replay_sha256'] = digest(discovery_photometry_replay.__file__)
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
    def replayed_records():
        for identity, old in old_records.items():
            if identity not in selected or identity in index:
                continue
            record = deepcopy(old)
            result = record.get('result', {})
            if 'cadence_identity' in result:
                curves = [c for c in extractions[record['extraction']]
                          if int(c['sector'][0]) in record['sectors']]
                seed = next((r['result'] for r in old_records.values()
                             if r['extraction'] == record['extraction'] and r['group'] == record['group']
                             and r.get('profile') == 'fixed-biweight-quarter-day' and r['state'] == 'complete'), None)
                result['csv_data'] = discovery_photometry_replay.replay(
                    curves, {'signals': [], 'checks': []}, manifest['options'], record, seed=seed)
                # Measurements already have verified lineage; only the exact
                # saved photons and subsequent vetting are being recomputed.
                result['candidates'] = [{k: v for k, v in c.items() if k not in ('vetting', 'analysis_lane')}
                                        for c in result['candidates']]
            yield record
    records = (() if set(index) == selected else replayed_records() if reuse_photometry else
               iter_search(extractions, {'signals': [], 'checks': []}, manifest['options'],
                           reference_extraction=manifest['reference_extraction'], reference_sectors=manifest['reference_sectors'],
                           profiles=manifest.get('profiles', PRESERVATION_PROFILES), restored=restored))
    for record in records:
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
        if set(index) == selected:
            # In partial runs, the next method may be the expensive unfinished
            # search. Do not recompute it to vet an already completed subset.
            break
    if set(index) != selected:
        raise ValueError('Replay did not cover every previous method.')
    if settings['script_sha256'] != digest(__file__) or settings['new_module_sha256'] != digest(source / 'services/worker/app/discovery/fitted_vetting.py'):
        raise ValueError('Recheck implementation changed during execution.')
    if weak_short_circuit and settings['screening_module_sha256'] != digest(source / 'services/worker/app/discovery/screening_execution.py'):
        raise ValueError('Screening execution changed during replay.')
    if reuse_photometry and settings['photometry_replay_sha256'] != digest(discovery_photometry_replay.__file__):
        raise ValueError('Photometry replay implementation changed during execution.')
    if any(digest(source / name) != sha for name, sha in previous['source'].items()):
        raise ValueError('Scientific source changed during replay.')
    if (digest(prior / 'index.json') != evidence['previous_index_sha256']
            or digest(prior / 'settings.json') != evidence['previous_settings_sha256']
            or (partial_outcome is not None and digest(partial_outcome) != evidence['terminal_outcome_sha256'])):
        raise ValueError('Source evidence changed during replay.')
    value = {'state': 'complete', 'methods': len(index), 'seconds': time.monotonic() - started,
             'settings_sha256': digest(output / 'settings.json'), 'index_sha256': digest(output / 'index.json'),
             'previous_state': evidence['previous_state'], 'available_source_methods': len(prior_index),
             'scope': 'Selected rechecks complete; the original search remains incomplete.' if partial_outcome else
                      'Selected rechecks of a completed original search.'}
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
    parser.add_argument('--partial-outcome', type=Path,
                        help='Recorded terminal timeout/failure for an incomplete, quiescent source. Recheck saved methods only; preserve incomplete coverage.')
    parser.add_argument('--reuse-photometry', action='store_true',
                        help='Reconstruct saved photometry without BLS; require exact equality to every saved cadence hash.')
    args = parser.parse_args()
    for name in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'MKL_NUM_THREADS', 'NUMBA_NUM_THREADS'):
        os.environ[name] = '1'
    os.environ.update(EXOPLANET_WORLD_WORK_ROOT=str(args.output / 'runtime'), EXOPLANET_WORLD_DISCOVERY_BLS_BACKEND='cpu')
    sys.path.insert(0, str(args.source / 'services/worker'))
    print(json.dumps(run(args.manifest, args.source, args.prior, args.output,
                         include_original=args.include_original, method_ids=args.method_ids,
                         weak_short_circuit=args.weak_short_circuit,
                         partial_outcome=args.partial_outcome,
                         reuse_photometry=args.reuse_photometry)), flush=True)


if __name__ == '__main__':
    main()
