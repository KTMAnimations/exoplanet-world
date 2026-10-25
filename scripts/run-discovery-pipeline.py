#!/usr/bin/env python3
"""Run a frozen, resumable blind campaign pipeline on prepared TESS photons.

Each completed method retains its candidates and blind timing fits. Large
filtered arrays are released after fitting; original input hashes and scientific
source/dependency fingerprints remain. This generates hypotheses, not calibrated
planet classifications. Scoring labels are not accepted by the runner.
"""
import argparse
import hashlib
from importlib.metadata import version, PackageNotFoundError
import json
import os
from pathlib import Path
import platform
import sys
import time


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def key(source, group, profile):
    return hashlib.sha256(json.dumps([source, group, profile]).encode()).hexdigest()


def run(manifest_path, source, output, *, refine=True, vet=False, vet_fits=False, tls_profiles=(), weak_short_circuit=False,
        reuse_reference_manifest=None, reuse_reference_results=None, reuse_reference_fitted=None,
        execution_order='individual-first', additional_views=False, additional_seconds=60., additional_workers=2):
    import fcntl
    import numpy as np
    from app.discovery.pipeline import iter_search
    from app.discovery.search_profiles import PRESERVATION_PROFILES
    from app.discovery.refinement import fit_profile
    from app.discovery.reports import json_numbers, vet_candidate
    if weak_short_circuit:
        if not vet:
            raise ValueError('Weak-check short-circuiting requires flux vetting.')
        from app.discovery.screening_execution import vet_candidate
    if vet_fits and not (refine and vet):
        raise ValueError('Fitted flux checks require blind refinement and original flux vetting.')
    if additional_views and not (vet and vet_fits and refine):
        raise ValueError('Additional views require original and fitted native checks.')
    if additional_views and (not 0 < additional_seconds < float('inf') or not 1 <= additional_workers <= 4):
        raise ValueError('Declare a finite positive view timeout and one to four workers.')
    if (bool(reuse_reference_manifest) != bool(reuse_reference_results)
            or reuse_reference_fitted is not None and reuse_reference_results is None):
        raise ValueError('Reference reuse requires both its manifest and completed results.')
    manifest = read(manifest_path)
    allowed = {'tic', 'partition', 'options', 'reference_extraction', 'reference_sectors', 'extractions', 'profiles', 'scope', 'star', 'stellar_source', 'input_coverage'}
    if set(manifest) - allowed or manifest['partition'] not in ('development', 'tuning', 'sealed-test', 'validation', 'test'):
        raise ValueError('Unsupported blind pipeline manifest fields or partition.')
    if set(manifest['options']) != {'period_min', 'period_max', 'trend_days', 'mask_known'} or manifest['options']['mask_known']:
        raise ValueError('Blind pipeline options cannot contain catalog masks or reference ephemerides.')
    tls_profiles = tuple(tls_profiles)
    available = {'baseline-reference', *manifest.get('profiles', PRESERVATION_PROFILES)}
    if len(set(tls_profiles)) != len(tls_profiles) or not set(tls_profiles) <= available:
        raise ValueError('Declare distinct TLS profiles which this run will prepare.')
    output.mkdir(parents=True, exist_ok=True)
    lock = (output / '.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    dependencies = {}
    for name in ('numpy', 'scipy', 'astropy', 'lightkurve', 'wotan', 'numba', 'celerite2',
                 'leo-vetter', 'batman-package', 'lmfit', 'matplotlib', 'transitleastsquares'):
        try:
            dependencies[name] = version(name)
        except PackageNotFoundError:
            dependencies[name] = 'absent'
    code = {str(p.relative_to(source)): digest(p) for p in sorted((source / 'services/worker/app').rglob('*.py'))}
    settings = {'manifest_sha256': digest(manifest_path), 'script_sha256': digest(__file__),
                'source': code, 'dependencies': dependencies, 'refine': refine, 'vet': vet, 'vet_fits': vet_fits,
                'tls_profiles': list(tls_profiles),
                'weak_short_circuit': weak_short_circuit,
                'python': sys.version, 'platform': platform.platform(),
                'partition': manifest['partition'], 'inputs': {}}
    if additional_views:
        settings.update(additional_views=True, additional_seconds=additional_seconds,
                        additional_workers=additional_workers,
                        additional_runner_sha256=digest(Path(__file__).with_name('discovery_additional_execution.py')))
    if execution_order != 'individual-first':
        if execution_order not in ('coverage-first', 'round-robin'):
            raise ValueError('Unknown campaign execution order')
        settings['execution_order'] = execution_order
    extractions = {}
    for item in manifest['extractions']:
        name = item['name']
        if name in extractions:
            raise ValueError('Duplicate extraction identity.')
        folder = Path(item['prepared'])
        metadata_path, arrays_path = folder / 'input-curves.json', folder / 'input-curves.npz'
        metadata = read(metadata_path)
        if (metadata['tic'] != manifest['tic'] or metadata['partition'] != manifest['partition']
                or metadata['state'] not in ('prepared', 'prepared_partial')
                or digest(arrays_path) != metadata['arrays_sha256']):
            raise ValueError('Prepared photons changed or belong to another target/partition.')
        with np.load(arrays_path, allow_pickle=False) as data:
            if data['columns'].tolist() != ['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector']:
                raise ValueError('Unsupported prepared photon schema.')
            rows = data['rows']
        details = {int(i['metadata']['sector']): i['metadata'] for i in metadata['inputs']}
        if set(np.unique(rows[:, 4])) != set(details):
            raise ValueError('Input metadata disagrees with its cadence identities.')
        extractions[name] = [dict(time=rows[rows[:, 4] == s, 0], raw=rows[rows[:, 4] == s, 1],
                                  flux=rows[rows[:, 4] == s, 2], error=rows[rows[:, 4] == s, 3],
                                  sector=rows[rows[:, 4] == s, 4], metadata=details[s]) for s in details]
        settings['inputs'][name] = {'arrays_sha256': digest(arrays_path), 'metadata_sha256': digest(metadata_path),
                                    'input_failures': metadata.get('input_failures', [])}
    reference_reuse = None
    reference_records = {}
    if reuse_reference_results is not None:
        from discovery_reference_reuse import load_reference
        reference_reuse = load_reference(reuse_reference_manifest, reuse_reference_results, reuse_reference_fitted,
                                         manifest, settings, key)
        reference_records = reference_reuse.records
        settings['reference_reuse'] = reference_reuse.receipt
    if (output / 'settings.json').exists() and read(output / 'settings.json') != settings:
        raise ValueError('Frozen pipeline inputs, implementation or options changed; use a new output.')
    save(output / 'settings.json', settings)
    index = read(output / 'index.json') if (output / 'index.json').exists() else {}
    records = {}
    for identity, record in index.items():
        path = output / 'methods' / (identity + '.json')
        if digest(path) != record['sha256']:
            raise ValueError('A completed pipeline result changed after publication.')
        records[identity] = read(path)
    if (output / 'complete.json').exists():
        complete = read(output / 'complete.json')
        if (complete['index_sha256'] != digest(output / 'index.json')
                or complete['settings_sha256'] != digest(output / 'settings.json')):
            raise ValueError('The completed pipeline summary has changed evidence.')
        if additional_views:
            additional = read(output / 'additional-complete.json')
            if (complete['additional_sha256'] != digest(output / 'additional-complete.json')
                    or additional['plan_sha256'] != digest(output / 'additional-plan.json')
                    or any(digest(output / 'additional' / (k + '.json')) != v
                           for k, v in additional['artifacts'].items())):
                raise ValueError('Completed additional evidence changed.')
        print(json.dumps({'state': 'reused', 'methods': len(index)}), flush=True)
        return complete

    def restored(source_name, group, requested_profiles):
        available_records = {**reference_records, **records}
        return {p: available_records[key(source_name, group['key'], p)]['result'] for p in requested_profiles
                if key(source_name, group['key'], p) in available_records
                and available_records[key(source_name, group['key'], p)]['state'] in ('complete', 'not_applicable')}

    started = time.monotonic()
    reused_ids = {identity for identity, record in records.items() if record.get('reference_reuse')}
    for record in iter_search(extractions, {'signals': [], 'checks': []}, manifest['options'],
            reference_extraction=manifest['reference_extraction'], reference_sectors=manifest['reference_sectors'],
            profiles=manifest.get('profiles', PRESERVATION_PROFILES), restored=restored,
            execution_order=execution_order):
        if record['kind'] == 'plan':
            save(output / 'plan.json', record)
            continue
        identity = key(record['extraction'], record['group'], record.get('profile'))
        if identity in records and records[identity]['state'] in ('complete', 'not_applicable'):
            continue
        if identity in reference_records and record.get('result') is reference_records[identity]['result']:
            # Publish in the normal search order, preserving alert grouping and
            # all other campaigns. No catalogue or model outcome selects reuse.
            record['reference_reuse'] = reference_records[identity]['reference_reuse']
            reused_ids.add(identity)
        result = record.get('result')
        if result is not None and 'csv_data' in result:
            values = result.pop('csv_data')
            rows = np.asarray(values if isinstance(values, np.ndarray) else list(values), dtype=float)
            result['cadence_identity'] = {'shape': list(rows.shape), 'dtype': rows.dtype.str,
                'sha256': hashlib.sha256(np.ascontiguousarray(rows).tobytes()).hexdigest()}
            if refine:
                result['timing_fits'] = fit_profile(rows, result['candidates'])
            if record['profile'] in tls_profiles:
                from app.discovery.tls_search import search as template_search
                template = template_search(rows, manifest.get('star', {}),
                    {k: manifest['options'][k] for k in ('period_min', 'period_max')})
                result['transit_template_search'] = template
                if refine:
                    template['timing_fits'] = fit_profile(rows, template['candidates'])
            if vet:
                # Apply a complete published vetting configuration to each
                # original hypothesis. Timing fits stay separate; never mix
                # the best metrics from different filters into a fake pass.
                named = np.rec.fromarrays(rows.T, names=result['columns'])
                context = {'tic': manifest['tic'], 'star': manifest.get('star', {}),
                           'stellar_source': manifest.get('stellar_source', 'MAST TIC'),
                           'candidates': result['candidates']}
                if record['profile'] == 'baseline-reference':
                    for candidate in result['candidates']:
                        candidate['analysis_lane'] = 'baseline'
                for candidate in result['candidates']:
                    vet_candidate(named, candidate, context)
                if vet_fits:
                    if weak_short_circuit:
                        from app.discovery.screening_execution import vet_fitted_hypotheses
                    else:
                        from app.discovery.fitted_vetting import vet_fitted_hypotheses
                    result['fitted_flux_vetting'] = vet_fitted_hypotheses(
                        named, result['candidates'], result['timing_fits'], context)
                if record['profile'] in tls_profiles:
                    template = result['transit_template_search']
                    template_context = {**context, 'candidates': template['candidates']}
                    for candidate in template['candidates']:
                        vet_candidate(named, candidate, template_context)
                    if vet_fits:
                        template['fitted_flux_vetting'] = vet_fitted_hypotheses(
                            named, template['candidates'], template['timing_fits'], template_context)
                del named
            del rows, values
        path = output / 'methods' / (identity + '.json')
        save(path, json_numbers(record))
        index[identity] = {'sha256': digest(path), 'state': record['state']}
        records[identity] = read(path)
        save(output / 'index.json', index)
        save(output / 'status.json', {'state': 'running', 'methods_completed': len(index), 'seconds': time.monotonic() - started})
        print(json.dumps({k: record[k] for k in ('extraction', 'group', 'profile', 'state') if k in record}), flush=True)
    additional = None
    if additional_views:
        from discovery_additional_execution import run as run_additional
        additional = run_additional(manifest_path, source, output, extractions, records, manifest['options'],
                                    seconds=additional_seconds, workers=additional_workers)
    if settings['manifest_sha256'] != digest(manifest_path) or settings['script_sha256'] != digest(__file__):
        raise ValueError('Frozen pipeline instructions changed during execution.')
    if code != {str(p.relative_to(source)): digest(p) for p in sorted((source / 'services/worker/app').rglob('*.py'))}:
        raise ValueError('Scientific implementation changed during execution.')
    if reference_reuse is not None:
        reference_reuse.verify()
        if not set(reference_records) <= set(index):
            raise ValueError('The new search plan did not visit every reused reference method.')
    complete = {'state': 'complete', 'methods': len(index), 'seconds': time.monotonic() - started,
                'states': {state: sum(r['state'] == state for r in index.values()) for state in ('complete', 'not_applicable', 'failed', 'unavailable')},
                'index_sha256': digest(output / 'index.json'), 'settings_sha256': digest(output / 'settings.json'),
                'scope': __doc__}
    if reference_reuse is not None:
        complete['reference_methods_reused'] = len(reused_ids)
    if additional is not None:
        complete.update(additional={k: additional[k] for k in ('state', 'total', 'finished', 'counts', 'unvisited', 'seconds')},
                        additional_sha256=digest(output / 'additional-complete.json'),
                        scheduled_searches_complete=(additional['counts']['complete'] == additional['total']
                            and not any(complete['states'][s] for s in ('failed', 'unavailable'))))
    save(output / 'complete.json', complete)
    save(output / 'status.json', complete)
    return complete


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('manifest', 'source', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--no-refinement', action='store_true', help='Engineering search-only check; not the fitted scientific policy.')
    parser.add_argument('--flux-vetting', action='store_true', help='Apply native published LEO-Vetter metrics; source/planet validation remains separate.')
    parser.add_argument('--fitted-flux-vetting', action='store_true', help='Retain an additional complete evaluation at each blind fitted ephemeris; requires flux vetting and refinement.')
    parser.add_argument('--transit-template-profiles', nargs='+', default=[],
                        help='Add pinned TLS2.0.1 exact template searches on these prepared profiles. Experimental; keep all BLS results.')
    parser.add_argument('--weak-short-circuit', action='store_true',
                        help='Defer remaining diagnostics after a proven native weak-check failure; retain every hypothesis.')
    parser.add_argument('--execution-order', choices=['individual-first', 'coverage-first', 'round-robin'], default='individual-first',
                        help='Choose campaign order, or interleave unchanged profiles across campaigns; reference search stays first.')
    parser.add_argument('--reuse-reference-manifest', type=Path,
                        help='Frozen manifest for an identical, completed original reference search.')
    parser.add_argument('--reuse-reference-results', type=Path,
                        help='Completed native reference results; source, runtime, photons and options must match.')
    parser.add_argument('--reuse-reference-fitted', type=Path,
                        help='Separate complete fitted checks, if the reference run did not include them.')
    parser.add_argument('--additional-views', action='store_true',
                        help='Run the fixed blind alias/campaign schedule after original and fitted native checks.')
    parser.add_argument('--additional-seconds', type=float, default=60., help='Wall limit per supplementary view; timeouts stay unresolved.')
    parser.add_argument('--additional-workers', type=int, default=2, help='Bounded supplementary worker count (1–4).')
    parser.add_argument('--additional-task', help=argparse.SUPPRESS)
    parser.add_argument('--additional-plan-sha', help=argparse.SUPPRESS)
    args = parser.parse_args()
    for name in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'MKL_NUM_THREADS', 'NUMBA_NUM_THREADS'):
        os.environ[name] = '1'
    os.environ.update(EXOPLANET_WORLD_WORK_ROOT=str(args.output / 'runtime'), EXOPLANET_WORLD_DISCOVERY_BLS_BACKEND='cpu')
    sys.path.insert(0, str(args.source / 'services/worker'))
    if args.additional_task:
        from discovery_additional_execution import worker
        worker(args.manifest, args.source, args.output, args.additional_task, args.additional_plan_sha)
        return
    run(args.manifest, args.source, args.output, refine=not args.no_refinement, vet=args.flux_vetting,
        vet_fits=args.fitted_flux_vetting, tls_profiles=args.transit_template_profiles,
        weak_short_circuit=args.weak_short_circuit,
        reuse_reference_manifest=args.reuse_reference_manifest, reuse_reference_results=args.reuse_reference_results,
        reuse_reference_fitted=args.reuse_reference_fitted, execution_order=args.execution_order,
        additional_views=args.additional_views, additional_seconds=args.additional_seconds,
        additional_workers=args.additional_workers)


if __name__ == '__main__':
    main()
