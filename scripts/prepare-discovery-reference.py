#!/usr/bin/env python3
"""Acquire exact reference photons without reading transit labels or predictions.

This produces only normalized input arrays and provenance. Search options and
scientific evaluation belong to the later, separately frozen search manifest.
"""
import argparse
import fcntl
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import shutil
import sys


def read(path):
    return json.loads(Path(path).read_text())


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def source_identity(source):
    return {str(p.relative_to(source)): digest(p)
            for p in sorted((source / 'services/worker/app').rglob('*.py'))}


def prepare(case, source, output, *, minimum_free_bytes=10 * 1024**3):
    import numpy as np
    from app.discovery import archive, ledger, science

    allowed = {'tic', 'partition', 'products', 'star', 'expected_input_hashes',
               'input_record_source', 'input_record_sha256'}
    if set(case) - allowed or not str(case['tic']).isdigit() or case['partition'] not in (
            'development', 'tuning', 'sealed-test', 'validation', 'test'):
        raise ValueError('Reference input must contain only acquisition metadata and a valid partition.')
    output.mkdir(parents=True, exist_ok=True)
    with (output / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        settings = {'case': case, 'source_files': source_identity(source),
                    'script_sha256': digest(__file__),
                    'dependencies': {name: version(name) for name in ('numpy', 'astropy')}}
        if (output / 'settings.json').exists() and read(output / 'settings.json') != settings:
            raise ValueError('Reference acquisition instructions changed; use a new output directory.')
        save(output / 'settings.json', settings)
        if (output / 'complete.json').exists():
            receipt = read(output / 'complete.json')
            if any(digest(output / name) != expected for name, expected in receipt['artifacts'].items()):
                raise ValueError('Completed reference photons or provenance changed.')
            return {'tic': case['tic'], 'state': 'reused'}
        if (output / 'selection.json').exists():
            selection = read(output / 'selection.json')
            if digest(output / 'selection.json') != read(output / 'selection-identity.json')['sha256']:
                raise ValueError('Frozen reference selection changed.')
        else:
            products = case['products']
            if not products:
                available = archive.host_products(case['tic'], 'auto')
                if not available:
                    raise archive.ArchiveError('No public reference observation is available.')
                products = archive.recent_products(available, 1)
            selection = {'products': products,
                         'star': case.get('star') or archive.star_details([case['tic']]).get(case['tic'], {}),
                         'basis': 'Exact supplied products; otherwise archive.recent_products: dated observations first, sector breaks ties.'}
            save(output / 'selection.json', selection)
            save(output / 'selection-identity.json', {'sha256': digest(output / 'selection.json')})
        tables, inputs = [], []
        sectors = set()
        for product in selection['products']:
            if (not archive.valid_light_curve(product)
                    or archive.tic_id(product['target_name']) != case['tic']
                    or product['sequence_number'] in sectors):
                raise ValueError('Reference products must belong to this target and distinct sectors.')
            sectors.add(product['sequence_number'])
            if shutil.disk_usage(output).free < minimum_free_bytes + 64 * 1024**2:
                raise RuntimeError('Reference acquisition reached the configured free-space reserve.')
            path = archive.download_product(product)
            # Never delete a shared cache or a user-supplied observation.
            path.resolve().relative_to((output / 'runtime').resolve())
            try:
                actual = digest(path)
                expected = case['expected_input_hashes'].get(product['dataURL'])
                if expected and expected != actual:
                    raise ValueError('Exact reference FITS bytes changed.')
                curve = science.load_curve(path, product, case['tic'])
                tables.append(np.column_stack([curve[k] for k in ('time', 'raw', 'flux', 'error', 'sector')]))
                inputs.append({'product': product, 'sha256': actual, 'metadata': curve['metadata']})
            finally:
                path.unlink(missing_ok=True)
                ledger.sync_files(path)
        if not tables:
            raise ValueError('No reference observations were acquired.')
        rows = np.concatenate(tables)
        rows = rows[np.argsort(rows[:, 0], kind='stable')]
        temporary = output / 'input-curves.tmp'
        with temporary.open('wb') as stream:
            np.savez_compressed(stream, rows=rows,
                                columns=['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector'])
        temporary.replace(output / 'input-curves.npz')
        save(output / 'input-curves.json', {'tic': case['tic'], 'partition': case['partition'],
             'state': 'prepared', 'inputs': inputs, 'arrays_sha256': digest(output / 'input-curves.npz'),
             'cadences': len(rows)})
        if source_identity(source) != settings['source_files'] or digest(__file__) != settings['script_sha256']:
            raise ValueError('Reference normalization source changed during acquisition.')
        save(output / 'complete.json', {'artifacts': {name: digest(output / name) for name in (
             'settings.json', 'selection.json', 'selection-identity.json', 'input-curves.npz', 'input-curves.json')}})
        return {'tic': case['tic'], 'state': 'prepared', 'products': len(inputs), 'cadences': len(rows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('input-plan', 'source', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--tic', required=True)
    parser.add_argument('--minimum-free-gib', type=float, default=10.)
    args = parser.parse_args()
    if not 1 <= args.minimum_free_gib <= 1000:
        parser.error('Choose a finite free-space reserve between 1 and 1000 GiB.')
    cases = [c for c in read(args.input_plan)['cases'] if c['tic'] == args.tic]
    if len(cases) != 1:
        parser.error('The input plan must contain this target exactly once.')
    for name in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'NUMBA_NUM_THREADS'):
        os.environ[name] = '1'
    os.environ['EXOPLANET_WORLD_WORK_ROOT'] = str(args.output / 'runtime')
    sys.path.insert(0, str(args.source / 'services/worker'))
    print(json.dumps(prepare(cases[0], args.source, args.output,
                            minimum_free_bytes=int(args.minimum_free_gib * 1024**3))), flush=True)


if __name__ == '__main__':
    main()
