#!/usr/bin/env python3
"""Run the pinned RAVEN models on explicit proposals and real FFI products.

Research-only: no probability threshold or production classification is enabled.
Requires an isolated environment with the official release dependencies/assets.
"""
import argparse
import csv
import fcntl
import importlib.metadata
import json
import math
import os
from pathlib import Path
import sys
import time
import traceback
from contextlib import ExitStack

from discovery_raven_inputs import (REVISION, FEATURE_DOMAIN_POLICY, TicConeTransport, GaiaCrossmatch,
                                    assess_feature_domains, assess_posteriors, save, sha,
                                    validate_lightcurves, validate_manifest,
                                    verify_release, vizier_mirror, VIZIER_MIRRORS)


def artifacts(folder):
    return {str(p.relative_to(folder)): sha(p) for p in sorted(folder.rglob('*'))
            if p.is_file() and not p.is_symlink()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--release-receipt', required=True, action='append', type=Path)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--cache-models', action='store_true',
                        help='Reuse verified model objects; keep native candidate processing independent')
    parser.add_argument('--vizier-server', choices=VIZIER_MIRRORS,
                        help='Use an explicit official Gaia catalogue mirror; recorded in the run identity')
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with (output / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(args, source, output)


def run(args, source, output):
    manifest = json.loads(args.manifest.read_text())
    rows = validate_manifest(manifest)
    assets = verify_release(source, args.release_receipt)
    lightcurves = validate_lightcurves(manifest)
    settings = {'manifest_sha256': sha(args.manifest), 'release_revision': REVISION,
                'release_files': assets, 'lightcurves': lightcurves,
                'runner': {p.name: sha(p) for p in
                           [Path(__file__), Path(__file__).with_name('discovery_raven_inputs.py'),
                            Path(__file__).with_name('discovery_raven_compat.py')]},
                'packages': {name: importlib.metadata.version(name) for name in
                             ('numpy', 'pandas', 'astropy', 'astroquery', 'torch', 'gpytorch',
                              'xgboost', 'scikit-learn', 'scipy')},
                # Recovery proposals are alternative blind peaks, not known
                # companion planets. Native recovery mode has no companion table.
                'seed': 0, 'mask_multi': manifest['proposal_origin'] == 'catalogue_ephemeris',
                'proposal_origin': manifest['proposal_origin'],
                'proposal_processing': ('independent' if manifest['proposal_origin'] == 'blind_search'
                                        else 'known_companion_system'),
                'skip_per_correction': True,
                'feature_domain_policy': FEATURE_DOMAIN_POLICY,
                'cache_models': args.cache_models,
                'classifiers': ['GP', 'XGB'], 'threshold': None}
    if args.cache_models:
        settings['runner']['discovery_raven_models.py'] = sha(Path(__file__).with_name('discovery_raven_models.py'))
    if getattr(args, 'vizier_server', None) is not None:
        settings['vizier_server'] = args.vizier_server
    settings_path = output / 'settings.json'
    if settings_path.exists() and json.loads(settings_path.read_text()) != settings:
        raise ValueError('Output belongs to different inputs, source or environment')
    if not settings_path.exists():
        save(settings_path, settings)
    complete = output / 'complete.json'
    if complete.exists():
        receipt = json.loads(complete.read_text())
        if receipt['settings_sha256'] != sha(settings_path):
            raise ValueError('Completed settings changed')
        for name, digest in receipt['artifacts'].items():
            if sha(output / name) != digest:
                raise ValueError(f'Completed artifact changed: {name}')
        print('Verified completed RAVEN assessment; reused without inference.', flush=True)
        return
    attempts = output / 'attempts'
    attempts.mkdir(exist_ok=True)
    attempt = attempts / f'{len(list(attempts.iterdir())) + 1:04}'
    attempt.mkdir()
    state = {'state': 'running', 'started_at': time.time(), 'attempt': attempt.name,
             'settings_sha256': sha(settings_path), 'candidates': rows, 'steps': [],
             'scope': 'Released-model inference on supplied observations; not independent accuracy or planet confirmation.'}

    def step(name, function):
        state['stage'] = name
        save(output / 'status.json', state)
        start = time.monotonic()
        result = function()
        state['steps'].append({'name': name, 'seconds': time.monotonic() - start,
                               'candidate_ids': state.get('active_candidate_ids', [])})
        return result

    stack = ExitStack()
    model_cache = None
    try:
        for key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'MKL_NUM_THREADS'):
            os.environ[key] = '1'
        sys.path.insert(0, str(source))
        os.chdir(source)
        import numpy as np
        import torch
        np.random.seed(0)
        torch.manual_seed(0)
        torch.set_num_threads(1)
        from CandidateSet import ML_Classification, utils
        stack.enter_context(vizier_mirror(utils, getattr(args, 'vizier_server', None)))
        from CandidateSet.CandidateSet import CandidateSet
        from Priors import priorutils
        from discovery_raven_compat import install, install_prior_integral
        state['compatibility'] = {'dispatch': install(ML_Classification),
                                  'prior': install_prior_integral(priorutils)}
        if args.cache_models:
            from discovery_raven_models import ModelCache
            model_cache = stack.enter_context(ModelCache(ML_Classification, source, assets))
        transport = TicConeTransport(attempt / 'catalog')
        gaia_crossmatch = GaiaCrossmatch(attempt / 'gaia-crossmatch')
        utils.Catalogs.query_object = transport
        lc_dir = attempt / 'lightcurves'
        lc_dir.mkdir()
        for row in lightcurves:
            path = Path(row['path'])
            (lc_dir / path.name).symlink_to(path)
            group = f"CandidateSet/PRF files/Sector {1 if row['sector'] < 4 else 4}/cam{row['camera']}_ccd{row['ccd']}/"
            if sum(name.startswith(group) and name.endswith('.fits') for name in assets) != 25:
                raise ValueError(f'Missing released PRF grid: {group}')
        selected = [r for r in rows if r['state'] == 'pending']
        blind = manifest['proposal_origin'] == 'blind_search'
        groups = [[r] for r in selected] if blind else ([selected] if selected else [])
        for group in groups:
            # Native detrending protects ALL supplied event windows even when
            # mask_multi=False. Alternative blind peaks must therefore have
            # separate native instances, not just separate final assessments.
            native_dir = attempt / 'candidates' / str(group[0]['native_candidate']) if blind else attempt
            native_dir.mkdir(parents=True, exist_ok=True)
            state['active_candidate_ids'] = [r['id'] for r in group]
            np.random.seed(0)
            torch.manual_seed(0)
            infile = native_dir / 'input.csv'
            mode = 'recovery' if blind else 'default'
            with infile.open('w') as stream:
                writer = csv.writer(stream)
                writer.writerow(['ticid', 'peak_sig', 'peak_per', 'peak_t0', 'peak_tdur', 'peak_depth']
                                if blind else ['ticid', 'candidate', 'per', 't0', 'tdur', 'depth'])
                for row in group if blind else rows:
                    writer.writerow([int(manifest['tic']), row['native_candidate'], row['per'],
                                     row['t0'], row['tdur'], row['depth']])
            c = CandidateSet(str(infile), infile_type=mode, lc_dir=str(lc_dir), dir_structure='single',
                             output_directory=str(native_dir), save_suffix='native', multiprocessing=0,
                             per_lim=[.5, 16], depth_lim=300)
            expected = {(int(manifest['tic']), r['native_candidate']) for r in group}
            if set(c.data.index) != expected:
                raise ValueError('Native RAVEN omitted declared supported candidates')
            step('locate supplied light curves', lambda: c.check_target_lcs(donwload_missing=False))
            supplied = {r['sector'] for r in lightcurves}
            if set(c.data.index) != expected or any(set(v) != supplied for v in c.data.sectors):
                raise ValueError('Native RAVEN omitted supplied sectors or candidates')
            step('TIC and Gaia sources', c.generate_sources)
            state['catalog_receipts'] = transport.receipts
            if set(c.sources) != {int(manifest['tic'])}:
                raise ValueError('Missing TIC source data')
            obj = c.sources[int(manifest['tic'])]
            state['source_quality'] = {'Gaia_dr3_flag': obj.Gaia_dr3_flag, 'no_gaia_id': obj.no_gaia_id}
            if obj.Gaia_dr3_flag == 'dr2_dr3_mis' and obj.no_gaia_id == 0:
                gaia_crossmatch.verify(manifest['tic'], obj, utils)
                state['gaia_crossmatches'] = gaia_crossmatch.receipts
            elif obj.Gaia_dr3_flag != 0 or obj.no_gaia_id != 0:
                raise ValueError('Incomplete Gaia identity or source data')
            for key in ('radius', 'mass', 'teff', 'dist', 'bp_rp', 'ruwe'):
                value = float(getattr(obj, key))
                if not math.isfinite(value) or (key != 'bp_rp' and value <= 0):
                    raise ValueError(f'Missing stellar input: {key}')
            try:
                step('per-sector transit measurements', lambda: c.generate_per_sector_data(skip_per_correction=True))
                step('centroid measurements', c.generate_centroiddata)
                step('aperture flux fractions', lambda: c.estimate_flux_fractions(rerun=False))
                step('nearby-source depths', lambda: c.estimate_nearby_depths(rerun=False))
                step('positional probabilities', c.generate_positional_probabilities)
                step('classifier features', lambda: c.generate_features(mask_multi=settings['mask_multi']))
                if set(c.features.index) != expected:
                    raise ValueError('Missing classifier feature rows')
                assess_feature_domains(group, {identity[1]: result.to_dict()
                    for identity, result in c.features.iterrows()})
                pending = {r['native_candidate'] for r in group if r['state'] == 'pending'}
                if pending:
                    # Catalogue-mode companions still participate in native
                    # processing unchanged; only supported scores are reported.
                    step('scenario priors', lambda: c.generate_priors(detection_file='detection_factors_New.csv'))
                    step('both released model families', lambda: c.classify_candidates(
                        ['GP', 'XGB'], model_suffix='_New', transform=True, uniform=False))
                    if model_cache:
                        state['model_cache'] = model_cache.summary()
                    step('posterior probabilities', lambda: c.validation(clf='mean', uniform=False))
                    if (not c.validation_results.index.is_unique
                            or set(c.validation_results.index) - expected):
                        raise ValueError('Unexpected or duplicate final candidate rows')
                    posteriors = {identity[1]: result.to_dict()
                                  for identity, result in c.validation_results.iterrows()
                                  if identity[1] in pending}
                    assess_posteriors(group, posteriors)
            except Exception as exc:
                if not blind:
                    raise
                for row in group:
                    row.update(state='incomplete', reason='native_candidate_failure',
                               error=f'{type(exc).__name__}: {exc}', failed_stage=state['stage'])
            for row in group:
                row['native_output'] = str(native_dir.relative_to(attempt))
            save(output / 'status.json', state)
        # Bind final results to the same photons and release assets verified at start.
        validate_lightcurves(manifest)
        verify_release(source, args.release_receipt)
        if sha(args.manifest) != settings['manifest_sha256']:
            raise ValueError('Manifest changed during inference')
        incomplete = [row['id'] for row in rows if row['state'] == 'incomplete']
        if incomplete:
            raise ValueError(f'Incomplete native assessments for candidates: {incomplete}')
        state.update(state='complete', finished_at=time.time())
        save(attempt / 'result.json', state)
        save(output / 'status.json', state)
        save(complete, {'settings_sha256': sha(settings_path),
                        'artifacts': {str(attempt.relative_to(output) / name): digest
                                      for name, digest in artifacts(attempt).items()}})
    except BaseException as exc:
        for row in rows:
            if row['state'] == 'pending':
                row['state'] = 'incomplete'
        state.update(state='failed', error=f'{type(exc).__name__}: {exc}', finished_at=time.time())
        save(attempt / 'result.json', state)
        save(output / 'status.json', state)
        traceback.print_exc()
        raise
    finally:
        stack.close()


if __name__ == '__main__':
    main()
