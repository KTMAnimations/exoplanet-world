#!/usr/bin/env python3
"""Prepare independent public extractions for the blind campaign pipeline.

Keep exact original reference photons. Archive metadata chooses supplemental
coverage; no labels or expected transit times enter acquisition or selection.
Checkpoint each product so interrupted acquisition does not repeat downloads.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def write_arrays(path, rows):
    import numpy as np
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    with temporary.open('wb') as stream:
        np.savez_compressed(stream, rows=rows,
                            columns=['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector'])
    temporary.replace(path)


def prepare(reference_manifest, source, output, *, plan_only=False, minimum_free_bytes=10 * 1024**3):
    import fcntl
    output.mkdir(parents=True, exist_ok=True)
    with (output / '.prepare.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _prepare(reference_manifest, source, output, plan_only=plan_only,
                        minimum_free_bytes=minimum_free_bytes)


def _prepare(reference_manifest, source, output, *, plan_only, minimum_free_bytes):
    import numpy as np
    from app.discovery import archive, science, ledger
    from app.discovery.coverage_inputs import resolve_inputs

    manifest = read(reference_manifest)
    if manifest['options']['mask_known']:
        raise ValueError('Blind campaign preparation cannot accept known transit masks.')
    output.mkdir(parents=True, exist_ok=True)
    reference = next(x for x in manifest['extractions'] if x['name'] == manifest['reference_extraction'])
    prepared = Path(reference['prepared'])
    metadata = read(prepared / 'input-curves.json')
    if (metadata['tic'] != manifest['tic'] or metadata['partition'] != manifest['partition']
            or metadata['arrays_sha256'] != digest(prepared / 'input-curves.npz')):
        raise ValueError('Original prepared observation identity or photons changed.')
    with np.load(prepared / 'input-curves.npz', allow_pickle=False) as data:
        if data['columns'].tolist() != ['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector']:
            raise ValueError('Unsupported reference photon schema.')
        original_rows = data['rows']
    required = set(manifest['reference_sectors'])
    original = {archive.product_identity(i['product']): i for i in metadata['inputs']
                if int(i['metadata']['sector']) in required}
    if {int(i['metadata']['sector']) for i in original.values()} != required:
        raise ValueError('Original reference sectors are missing.')
    if any(np.sum(original_rows[:, 4] == sector) < 200 for sector in required):
        raise ValueError('Original reference photons are missing or incomplete.')
    source_hashes = {str(p.relative_to(source)): digest(p)
                     for p in sorted((source / 'services/worker/app').rglob('*.py'))}
    settings = {'reference_manifest_sha256': digest(reference_manifest),
                'reference_metadata_sha256': digest(prepared / 'input-curves.json'),
                'reference_arrays_sha256': metadata['arrays_sha256'],
                'source': source_hashes, 'script_sha256': digest(__file__)}
    if (output / 'settings.json').exists() and read(output / 'settings.json') != settings:
        raise ValueError('Frozen preparation changed; use another output directory.')
    save(output / 'settings.json', settings)
    if (output / 'complete.json').exists():
        completed = read(output / 'complete.json')
        for name, expected in completed['artifacts'].items():
            if digest(output / name) != expected:
                raise ValueError('Completed preparation evidence changed.')
        return {**completed['result'], 'state': 'reused'}
    if (output / 'plan.json').exists():
        plan = read(output / 'plan.json')
        if digest(output / 'inventory.json') != read(output / 'plan-identity.json')['inventory_file_sha256']:
            raise ValueError('Frozen archive inventory changed.')
        if digest(output / 'plan.json') != read(output / 'plan-identity.json')['plan_sha256']:
            raise ValueError('Frozen coverage plan changed.')
    else:
        plan, inventory = resolve_inputs(manifest['tic'], [i['product'] for i in original.values()])
        save(output / 'inventory.json', inventory)
        save(output / 'plan.json', plan)
        save(output / 'plan-identity.json', {'plan_sha256': digest(output / 'plan.json'),
                                          'inventory_file_sha256': digest(output / 'inventory.json')})
    if plan_only:
        return {'state': 'planned', 'extractions': len(plan['extractions']),
                'products': sum(len(g['products']) for g in plan['extractions'])}

    def product_rows(product):
        identity = archive.product_identity(product)
        folder = output / 'products' / identity
        path, status = folder / 'input-curves.npz', folder / 'input-curves.json'
        if status.exists():
            old = read(status)
            if old['product'] != product or old['state'] != 'prepared' or old['arrays_sha256'] != digest(path):
                raise ValueError('Prepared supplemental product changed.')
            with np.load(path, allow_pickle=False) as data:
                return data['rows'], old['input']
        if identity in original:
            item = original[identity]
            rows = original_rows[original_rows[:, 4] == item['metadata']['sector']]
        else:
            if shutil.disk_usage(output).free < minimum_free_bytes + 64 * 1024**2:
                raise RuntimeError('Preparation stopped at the configured free-space reserve.')
            downloaded = archive.download_product(product)
            # This script owns its runtime cache. Never remove shared inputs.
            downloaded.resolve().relative_to((output / 'runtime').resolve())
            try:
                file_hash = digest(downloaded)
                curve = science.load_curve(downloaded, product, manifest['tic'])
                rows = np.column_stack([curve[k] for k in ('time', 'raw', 'flux', 'error', 'sector')])
                item = {'product': product, 'sha256': file_hash, 'metadata': curve['metadata']}
            finally:
                downloaded.unlink(missing_ok=True)
                ledger.sync_files(downloaded)
        write_arrays(path, rows)
        save(status, {'state': 'prepared', 'product': product, 'input': item, 'arrays_sha256': digest(path)})
        return rows, item

    extractions, coverage = [], []
    for group in plan['extractions']:
        tables, inputs, unavailable = [], [], []
        for product in group['products']:
            try:
                rows, item = product_rows(product)
            except archive.ArchiveError as error:
                # Only the native quality-count failure is skippable. Identity,
                # time system, corrupt FITS and download failures remain errors.
                quality = (getattr(error, 'failure_kind', None) == 'data_quality'
                           or str(error) == 'Fewer than 200 usable cadences remain after quality filtering.')
                if group['role'] == 'reference' or not quality:
                    raise
                unavailable.append({'product': product, 'failure_kind': 'data_quality', 'error': str(error)})
                continue
            tables.append(rows)
            inputs.append(item)
        state = 'unavailable' if not tables else 'prepared_partial' if unavailable else 'prepared'
        detail = {'name': group['name'], 'state': state, 'requested_sectors': group['sectors'],
                  'prepared_sectors': [int(i['metadata']['sector']) for i in inputs], 'input_failures': unavailable}
        coverage.append(detail)
        save(output / 'coverage.json', {'tic': manifest['tic'], 'extractions': coverage})
        if not tables:
            continue
        rows = np.concatenate(tables)
        rows = rows[np.argsort(rows[:, 0], kind='stable')]
        folder = output / 'extractions' / group['name']
        write_arrays(folder / 'input-curves.npz', rows)
        save(folder / 'input-curves.json', {'tic': manifest['tic'], 'partition': manifest['partition'],
             'state': state, 'inputs': inputs, 'input_failures': unavailable,
             'arrays_sha256': digest(folder / 'input-curves.npz'), 'cadences': len(rows)})
        extractions.append({'name': group['name'], 'prepared': str(folder.resolve())})
    result = {k: manifest[k] for k in ('tic', 'partition', 'options')}
    result.update(reference_extraction='reference', reference_sectors=sorted(required), extractions=extractions,
                  star=manifest.get('star', {}), stellar_source=manifest.get('stellar_source', 'MAST TIC'),
                  input_coverage={'plan_sha256': digest(output / 'plan.json'), 'extractions': coverage},
                  scope='Automatic archive coverage; exact original reference retained, independent extractions separate.')
    if settings['reference_manifest_sha256'] != digest(reference_manifest) or settings['script_sha256'] != digest(__file__):
        raise ValueError('Preparation instructions changed during acquisition.')
    if source_hashes != {str(p.relative_to(source)): digest(p)
                         for p in sorted((source / 'services/worker/app').rglob('*.py'))}:
        raise ValueError('Scientific source changed during acquisition.')
    save(output / 'search-manifest.json', result)
    summary = {'state': 'prepared', 'extractions': len(extractions), 'input_failures': sum(len(c['input_failures']) for c in coverage),
               'manifest_sha256': digest(output / 'search-manifest.json')}
    artifacts = {str(p.relative_to(output)): digest(p) for pattern in
                 ('extractions/*/input-curves.*', 'products/*/input-curves.*') for p in output.glob(pattern)}
    artifacts.update({name: digest(output / name) for name in
                      ('search-manifest.json', 'coverage.json', 'settings.json', 'inventory.json', 'plan.json', 'plan-identity.json')})
    save(output / 'complete.json', {'result': summary, 'artifacts': artifacts})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('reference-manifest', 'source', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--plan-only', action='store_true')
    parser.add_argument('--minimum-free-gib', type=float, default=10.)
    args = parser.parse_args()
    if not 1 <= args.minimum_free_gib <= 1000:
        parser.error('Choose a finite free-space reserve between1and1000GiB.')
    for key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'NUMBA_NUM_THREADS'):
        os.environ[key] = '1'
    os.environ['EXOPLANET_WORLD_WORK_ROOT'] = str(args.output / 'runtime')
    sys.path.insert(0, str(args.source / 'services/worker'))
    print(json.dumps(prepare(args.reference_manifest, args.source, args.output, plan_only=args.plan_only,
                             minimum_free_bytes=int(args.minimum_free_gib * 1024**3))), flush=True)


if __name__ == '__main__':
    main()
