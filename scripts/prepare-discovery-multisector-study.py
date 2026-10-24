#!/usr/bin/env python3
"""Stage exact public photons for a separate development coverage experiment.

The manifest chooses observations without inspecting flux or planet timings.
This performs FITS validation/normalization only, never a transit search.
Unusable products remain explicit failures in a partial-coverage record; valid
observations are preserved. Subsequent search-window limits must also be shown.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def pack_curves(curves):
    import numpy as np
    columns = ['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector']
    rows = np.concatenate([np.column_stack([c[k] for k in ('time', 'raw', 'flux', 'error', 'sector')]) for c in curves])
    # Stable ordering retains each product's own cadence identity even where
    # two observing sectors overlap. No new measurements or errors are fitted.
    return rows[np.argsort(rows[:, 0], kind='stable')], columns


def prepare_case(case, output, benchmark_root):
    import numpy as np
    from app.discovery import archive, science
    folder = output / 'cases' / case['tic']
    folder.mkdir(parents=True, exist_ok=True)
    result_path, data_path = folder / 'input-curves.json', folder / 'input-curves.npz'
    case_digest = hashlib.sha256(json.dumps(case, sort_keys=True).encode()).hexdigest()
    if result_path.exists():
        prior = json.loads(result_path.read_text())
        if prior['case_sha256'] != case_digest:
            raise ValueError('Prepared case metadata changed; use a new experiment.')
        if prior['state'] in {'prepared', 'prepared_partial'}:
            if digest(data_path) != prior['arrays_sha256']:
                raise ValueError('Prepared photons changed after their manifest was written.')
            return {'tic': case['tic'], 'state': 'reused'}
        return {'tic': case['tic'], 'state': prior['state']}
    started = time.monotonic()
    record = {'tic': case['tic'], 'partition': 'development', 'case_sha256': case_digest,
              'state': 'preparing', 'inputs': [], 'input_failures': [], 'scope': __doc__}
    try:
        curves = []
        original = {i['product']['dataURL']: i['sha256'] for i in case.get('inputs', [])}
        for product in case['products']:
            if shutil.disk_usage(benchmark_root).free < 20 * 1024**3 + 64 * 1024**2:
                raise RuntimeError('Preparation stopped to preserve the 20 GiB system reserve.')
            actual = None
            try:
                path = archive.download_product(product)
                actual = digest(path)
                if product['dataURL'] in original and original[product['dataURL']] != actual:
                    raise ValueError('A shared baseline product changed its exact bytes.')
                curve = science.load_curve(path, product, case['tic'])
            except archive.ArchiveError as error:
                record['input_failures'].append({'product': product, 'sha256': actual,
                                                'error': type(error).__name__ + ': ' + str(error)})
                continue
            curves.append(curve)
            record['inputs'].append({'product': product, 'sha256': actual, 'metadata': curve['metadata']})
        if not curves:
            raise ValueError('No supported public products in the declared observation selection.')
        rows, columns = pack_curves(curves)
        temporary = data_path.with_suffix('.tmp')
        with temporary.open('wb') as stream:
            np.savez_compressed(stream, rows=rows, columns=columns)
        temporary.replace(data_path)
        record.update(state='prepared_partial' if record['input_failures'] else 'prepared',
                      arrays_sha256=digest(data_path), cadences=len(rows),
                      columns=columns, selection=case['coverage_selection'])
    except Exception as error:
        record.update(state='failed', error=type(error).__name__ + ': ' + str(error))
    record['seconds'] = time.monotonic() - started
    save(result_path, record)
    return {'tic': case['tic'], 'state': record['state'], 'seconds': round(record['seconds'], 2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('manifest', 'source', 'output', 'benchmark-root'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--workers', type=int, choices=(1, 2), default=2)
    args = parser.parse_args()
    for key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'NUMBA_NUM_THREADS'):
        os.environ[key] = '1'
    os.environ.update(EXOPLANET_WORLD_WORK_ROOT=str(args.output / 'runtime'), MPLBACKEND='Agg')
    sys.path.insert(0, str(args.source / 'services/worker'))
    os.nice(10)
    args.output.mkdir(parents=True, exist_ok=True)
    import fcntl
    lock = (args.output / '.prepare.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    manifest = json.loads(args.manifest.read_text())
    assert all(c['partition'] == 'development' for c in manifest['cases'])
    source_files = {str(p.relative_to(args.source)): digest(p) for p in sorted((args.source / 'services/worker/app').rglob('*.py'))}
    settings = {'scope': __doc__, 'manifest_sha256': digest(args.manifest),
                'source_files': source_files, 'script_sha256': digest(__file__)}
    path = args.output / 'prepare-settings.json'
    if path.exists() and json.loads(path.read_text()) != settings:
        raise ValueError('Frozen preparation inputs or source changed; use a new experiment.')
    save(path, settings)
    used = sum(p.stat().st_size for p in args.benchmark_root.rglob('*') if p.is_file())
    # Each request is bounded to 32 MiB by the archive client. Reserve twice
    # that for compressed arrays/cache per product before the first download.
    upper_bound = sum(len(c['products']) for c in manifest['cases']) * 64 * 1024**2
    if used + upper_bound > 80_000_000_000:
        raise RuntimeError('Worst-case preparation exceeds the authorized temporary-data cap.')
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        tasks = [pool.submit(prepare_case, c, args.output, args.benchmark_root) for c in manifest['cases']]
        for task in as_completed(tasks):
            print(json.dumps(task.result()), flush=True)
    assert source_files == {str(p.relative_to(args.source)): digest(p) for p in sorted((args.source / 'services/worker/app').rglob('*.py'))}


if __name__ == '__main__':
    main()
