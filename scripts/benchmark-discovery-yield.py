#!/usr/bin/env python3
"""Fixed-input, mixed-pipeline full-history qualification. Never uses live jobs.

Prepare freezes hosts before reading flux; development and test hosts differ.
Search options, injection seeds, input bytes, failures and source hashes travel
with results. Historical corpora are exclusions, not an unopened test set.
"""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor, as_completed
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import sys
import time
import traceback

os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', MPLBACKEND='Agg')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/worker'))
SEED = 'discovery-yield-20261028-v1'
POLICY = {'period_min': .5, 'period_max': 60., 'trend_days': 2., 'mask_known': False,
          'max_signals': 3, 'max_trial_periods': 2000000}


def digest(value):
    return hashlib.sha256(value).hexdigest()


def save(path, value):
    from app.discovery.reports import json_numbers
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(json_numbers(value), indent=2, allow_nan=False) + '\n')
    temp.replace(path)


def source_hashes():
    return {str(p.relative_to(ROOT)): digest(p.read_bytes())
            for p in [Path(__file__), *sorted(p for p in (ROOT / 'services/worker/app/discovery').rglob('*')
                                             if p.is_file() and p.suffix in {'.py', '.json'})]}


def isolate_work(path):
    # Both names are supported in deployments; an inherited higher-priority
    # value must never direct a local benchmark into the live runtime.
    value = str(Path(path).resolve())
    os.environ.update(EXORELAY_WORK_ROOT=value, EXOPLANET_WORLD_WORK_ROOT=value)


def prepare(args):
    from app.discovery import archive
    if args.output.exists():
        raise ValueError('Use a new directory: the host selection is immutable.')
    args.output.mkdir(parents=True)
    isolate_work(args.output / 'archive-runtime')
    excluded = set()
    for file in args.exclude:
        data = json.loads(file.read_text())
        excluded.update(str(i['tic']) for i in data.get('inputs', []))
    selected = []
    snapshot = json.loads(args.snapshots.read_text()) if args.snapshots else None
    for pipeline in ('SPOC', 'TESS-SPOC', 'QLP'):
        response = snapshot['listings'][pipeline] if snapshot else archive.observations(sector=args.sector, source=pipeline, size=500)
        targets = sorted({str(int(r['target_name'])) for r in response['data'] if archive.valid_light_curve(r)},
                         key=lambda tic: digest((SEED + pipeline + tic).encode()))
        chosen = [tic for tic in targets if tic not in excluded][:args.per_pipeline]
        if len(chosen) != args.per_pipeline:
            raise ValueError('Not enough disjoint hosts in the frozen first archive page.')
        for i, tic in enumerate(chosen):
            selected.append({'tic': tic, 'pipeline': pipeline,
                             'partition': 'development' if i < args.per_pipeline // 2 else 'test'})
            excluded.add(tic)
    selection = {'seed': SEED, 'sector': args.sector, 'hosts': selected,
                 'scope': 'Hash order in first 500 archive records per pipeline; not a sky-random population.',
                 'exclusion_manifest_hashes': {str(p): digest(p.read_bytes()) for p in args.exclude}}
    save(args.output / 'selection.json', selection)
    print('Frozen', len(selected), 'host identities before flux retrieval', flush=True)
    try:
        if snapshot:
            stars = {str(r['ID']): {key: archive.number(r.get(source)) for key, source in
                [('tmag','Tmag'), ('radius','rad'), ('mass','mass'), ('teff','Teff'), ('logg','logg'),
                 ('metallicity','MH'), ('ra','ra'), ('dec','dec'), ('contamination','contratio')]}
                for r in snapshot['stars']} if isinstance(snapshot['stars'], list) else {}
        else:
            stars = archive.star_details([i['tic'] for i in selected])
    except archive.ArchiveError:
        stars = {}

    def fetch(item):
        item = {**item, 'state': 'unavailable', 'products': [], 'star': stars.get(item['tic'], {})}
        try:
            if snapshot:
                saved = snapshot['hosts'][item['tic']]
                if saved.get('error'):
                    raise ValueError(saved['error'])
                rows = saved['data']
                sectors = sorted({int(p['sequence_number']) for p in rows if archive.valid_light_curve(p)})
                available = archive.select_manifest_products(rows, item['tic'], sectors, item['pipeline'])
            else:
                available = archive.host_products(item['tic'], item['pipeline'])
            # At most twelve real sectors in this bounded qualification sample.
            # Explicitly preserve early data alongside the recent eight.
            if len(available) > 12:
                recent = archive.recent_products(available, 8)
                used = {int(p['sequence_number']) for p in recent}
                early = [p for p in available if int(p['sequence_number']) not in used][:4]
                chosen = early + recent
            else:
                chosen = available
            item['available_sectors'] = [int(p['sequence_number']) for p in available]
            for product in chosen:
                path = archive.download_product(product)
                item['products'].append({'product': product, 'path': str(path), 'sha256': digest(path.read_bytes())})
            if not chosen:
                raise ValueError('No supported public photometry.')
            item['state'] = 'ready'
        except Exception as exc:
            item['error'] = str(exc)
        save(args.output / 'hosts' / f"{item['tic']}.json", item)
        return item

    with ThreadPoolExecutor(max_workers=2) as pool:
        items = []
        for future in as_completed([pool.submit(fetch, i) for i in selected]):
            item = future.result(); items.append(item)
            print(item['tic'], item['pipeline'], item['state'], len(item['products']), flush=True)
    save(args.output / 'manifest.json', {'schema': 1, 'selection': selection,
         'policy': POLICY, 'inputs': sorted(items, key=lambda i: i['tic']), 'preparer_sha256': digest(Path(__file__).read_bytes())})


def fetch(args):
    """Restore pinned products without refreshing host selection or stellar data."""
    from app.discovery import archive
    if args.output.exists():
        raise ValueError('Use a new restoration directory.')
    args.output.mkdir(parents=True)
    isolate_work(args.output / 'archive-runtime')
    manifest = json.loads(args.manifest.read_text())
    for item in manifest['inputs']:
        if item['state'] != 'ready':
            continue  # Unavailable frozen inputs are not replaced.
        for product in item['products']:
            path = archive.download_product(product['product'])
            if digest(path.read_bytes()) != product['sha256']:
                raise ValueError('Restored FITS bytes differ from the frozen input.')
            product['path'] = str(path.resolve())
    manifest['restoration'] = {'manifest_sha256': digest(args.manifest.read_bytes()),
                               'script_sha256': digest(Path(__file__).read_bytes())}
    save(args.output / 'manifest.json', manifest)
    print('Restored byte-pinned inputs:', args.output / 'manifest.json')


def injection(curves, item, index):
    import numpy as np
    import batman
    from app.discovery.science import phase
    rng = np.random.default_rng(int(digest(f'{SEED}:{item["tic"]}:{index}'.encode())[:16], 16))
    mass, radius = item['star'].get('mass'), item['star'].get('radius')
    if not mass or not radius or not .05 <= mass <= 5 or not .05 <= radius <= 10:
        raise ValueError('Measured stellar geometry unavailable; do not substitute a synthetic star.')
    period = float(np.exp(rng.uniform(np.log(16), np.log(60))))
    depth = [300., 1000., 3000.][index % 3]
    rp, b = math.sqrt(depth / 1e6), float(rng.uniform(0, .8))
    axis = (2942.2062175044193 * mass * period**2 / (4 * math.pi**2))**(1/3) / radius
    if axis <= 1 + rp:
        raise ValueError('Invalid injected orbit for measured stellar geometry.')
    epoch = min(float(c['time'].min()) for c in curves) + float(rng.uniform(0, period))
    duration = period / math.pi * math.asin(math.sqrt(((1+rp)**2-b*b)/(axis*axis-b*b)))
    params = batman.TransitParams()
    params.per, params.t0, params.rp, params.a = period, epoch, rp, axis
    params.inc, params.ecc, params.w = math.degrees(math.acos(b / axis)), 0., 90.
    params.u, params.limb_dark = [.3, .2], 'quadratic'
    output, observed = [], set()
    for curve in curves:
        t = curve['time']; exposure = float(np.median(np.diff(t)))
        model = batman.TransitModel(params, t, supersample_factor=7, exp_time=exposure).light_curve(params)
        output.append({**curve, 'flux': curve['flux'] * model, 'raw': curve['raw'] * model})
        inside = abs(phase(t, period, epoch)) < duration / 2
        cycles, counts = np.unique(np.rint((t[inside]-epoch)/period).astype(int), return_counts=True)
        observed.update(int(c) for c, count in zip(cycles, counts) if count >= 2)
    return output, {'period_days': period, 'epoch_btjd': epoch, 'duration_hours': duration*24,
                    'nominal_depth_ppm': depth, 'eligible': len(observed) >= 2, 'covered_events': len(observed)}


def execute(case):
    import numpy as np
    from app.discovery import science, reports
    from app.discovery.cadence import write_curve
    item, kind, output, method, policy = case
    out = Path(output) / method / (item['tic'] + '-' + kind)
    record = {'tic': item['tic'], 'pipeline': item['pipeline'], 'partition': item['partition'], 'kind': kind,
              'method': method, 'policy': policy}
    start = time.monotonic(); cpu = time.process_time()
    isolate_work(Path(output) / 'work' / method)
    try:
        if item['state'] != 'ready':
            raise ValueError(item.get('error', 'Archive input unavailable'))
        curves = []
        for product in item['products']:
            path = Path(product['path'])
            if digest(path.read_bytes()) != product['sha256']:
                raise ValueError('Frozen FITS bytes changed.')
            curves.append(science.load_curve(path, product['product'], item['tic']))
        if kind.startswith('injection'):
            curves, record['truth'] = injection(curves, item, int(kind[-1]))
        elif kind == 'inverted':
            curves = [{**c, 'flux': 2-c['flux'], 'raw': 2-c['raw']} for c in curves]
        elif kind == 'block-permuted':
            rng = np.random.default_rng(int(digest((SEED+item['tic']).encode())[:16], 16))
            modified = []
            for c in curves:
                order = np.array_split(np.arange(len(c['time'])), max(1, int(np.ptp(c['time'])/.5)))
                shuffled = np.concatenate([order[i] for i in rng.permutation(len(order))])
                modified.append({**c, 'flux': c['flux'][shuffled], 'raw': c['raw'][shuffled], 'error': c['error'][shuffled]})
            curves = modified
        known = {'signals': [], 'checks': []}  # Blind search; no truth enters discovery.
        if method == 'baseline':
            from app.discovery.archive import expand_products, recent_products
            products = [p['product'] for p in item['products']]
            requested = recent_products(products, 1)
            chosen, _ = expand_products(requested, products)
            sectors = {int(p['sequence_number']) for p in chosen}
            options = {**policy, 'period_max': 15., 'max_trial_periods': 600000,
                       'reference_sectors': [int(p['sequence_number']) for p in requested]}
            selected = [c for c in curves if int(c['sector'][0]) in sectors]
            result = science.search(selected, known, options, lambda *_: None)
        else:
            # The candidate implementation must be frozen before opening test hosts.
            from app.discovery.history import search
            result = search(curves, known, policy, lambda *_: None)
        out.mkdir(parents=True, exist_ok=True)
        rows = result.pop('csv_data'); write_curve(out, item['tic'], result['columns'], rows)
        from app.discovery.cadence import write_table
        for lane, values in result.pop('lane_data', {}).items():
            write_table(out/f'curve-{item["tic"]}-{lane}.npz', values['columns'], values['rows'])
        result.update(tic=item['tic'], star=item['star'], known=known, products=[c['metadata'] for c in curves],
                      options=policy)
        reports.build_reports(out, result, render=False)
        record['candidates'] = result['candidates']
        record['state'] = 'complete'
        record['review_triggers'] = sum(c.get('vetting', {}).get('status') == 'clear' for c in result['candidates'])
        if 'truth' in record:
            truth = record['truth']
            def matches(c):
                return abs(c['period_days']/truth['period_days']-1) <= .001 and abs(science.phase(
                    c['epoch_btjd'], truth['period_days'], truth['epoch_btjd'])) <= truth['duration_hours']/24
            found = [c for c in result['candidates'] if matches(c)]
            record.update(detected=bool(found), retained=any(c.get('vetting', {}).get('status') == 'clear' for c in found))
    except Exception as exc:
        record.update(state='failed', error=str(exc), traceback=traceback.format_exc())
    record.update(wall_seconds=time.monotonic()-start, cpu_seconds=time.process_time()-cpu,
                  source_attribution='not_evaluated', novelty='not_evaluated', planet_validation='not_evaluated')
    save(out/'receipt.json', record)
    return record


def run(args):
    if args.output.exists():
        raise ValueError('Use a new immutable run directory.')
    manifest = json.loads(args.manifest.read_text()); before = source_hashes()
    items = [i for i in manifest['inputs'] if i['partition'] == args.partition]
    kinds = ['native', 'inverted', 'block-permuted', 'injection0', 'injection1', 'injection2']
    cases = [(i, k, str(args.output), m, manifest['policy']) for i in items for k in kinds for m in ('baseline', 'history')]
    save(args.output/'frozen-run.json', {'manifest_sha256': digest(args.manifest.read_bytes()), 'source_hashes': before,
                                       'partition': args.partition, 'planned_cases': len(cases)})
    records = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for f in as_completed([pool.submit(execute, c) for c in cases]):
            record = f.result(); records.append(record)
            print(len(records), '/', len(cases), record['tic'], record['kind'], record['state'], flush=True)
    if before != source_hashes():
        raise ValueError('Source changed during a frozen run; discard results.')
    save(args.output/'results.json', {'manifest_sha256': digest(args.manifest.read_bytes()), 'source_hashes': before,
                                     'records': records})


def main():
    p = argparse.ArgumentParser(description=__doc__); sub = p.add_subparsers(dest='command', required=True)
    a = sub.add_parser('prepare'); a.add_argument('--output', type=Path, required=True)
    a.add_argument('--sector', type=int, default=76); a.add_argument('--per-pipeline', type=int, default=4)
    a.add_argument('--exclude', type=Path, nargs='+', required=True); a.set_defaults(function=prepare)
    a.add_argument('--snapshots', type=Path, help='Frozen MAST responses acquired through another authorized network')
    a = sub.add_parser('fetch'); a.add_argument('--manifest', type=Path, required=True)
    a.add_argument('--output', type=Path, required=True); a.set_defaults(function=fetch)
    a = sub.add_parser('run'); a.add_argument('--manifest', type=Path, required=True)
    a.add_argument('--output', type=Path, required=True); a.add_argument('--partition', choices=['development','test'], required=True)
    a.add_argument('--workers', type=int, choices=range(1,5), default=2); a.set_defaults(function=run)
    args = p.parse_args(); args.function(args)


if __name__ == '__main__':
    main()
