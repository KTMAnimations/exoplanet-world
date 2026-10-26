#!/usr/bin/env python3
"""Bounded, isolated real-photon test of the additional binary campaign.

Provide a frozen binary-cohort.json and toi/planets/teb/kostov.csv in --root.
Retrieve public inputs on a network host, then copy the root and run locally.
No production ledger, automatic selector or observations are changed.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services' / 'worker'))


def write(path, value):
    def finite(item):
        if isinstance(item, dict):
            return {k: finite(v) for k, v in item.items()}
        if isinstance(item, list):
            return [finite(v) for v in item]
        if isinstance(item, (float, np.floating)):
            return float(item) if np.isfinite(item) else None
        if isinstance(item, np.generic):
            return item.item()
        return item
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(finite(value), indent=2, allow_nan=False))
    tmp.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--retrieve-only', action='store_true')
    parser.add_argument('--timing', choices=('span', 'observed'), default='span')
    args = parser.parse_args()
    root = args.root.resolve()
    os.environ['EXOPLANET_WORLD_WORK_ROOT'] = str(root / 'work')
    from app.discovery import archive, hunt, hunt_catalog
    from app.discovery.science import load_curve
    from app.rubin.science import transit_model, TIME_OFFSET
    roster = json.loads((root / 'binary-cohort.json').read_text())['roster']
    data = hunt.parse_catalogs(*((root / (name + '.csv')).read_bytes() for name in ('toi', 'planets', 'teb')))
    evidence = hunt_catalog.extend(data, (root / 'kostov.csv').read_bytes())
    signatures = {str(Path(p).name): hashlib.sha256(Path(p).read_bytes()).hexdigest()
                  for p in (__file__, hunt.__file__, hunt_catalog.__file__)}
    suffix = '' if args.timing == 'span' else '-observed'
    outcome = {'additional_catalog': evidence, 'source_sha256': signatures, 'timing': args.timing, 'cases': []}
    for row in roster:
        tic = row['TIC']
        folder = root / 'cases' / tic
        folder.mkdir(parents=True, exist_ok=True)
        started, cpu = time.monotonic(), time.process_time()
        case = {'tic': tic, 'state': 'failed', 'attempted': True}
        try:
            manifest = folder / 'inputs.json'
            if args.retrieve_only:
                if not manifest.exists():
                    products = archive.recent_products(archive.host_products(tic), 2)
                    if not products:
                        raise ValueError('No public pipeline light curve available')
                    inputs = []
                    for product, path in zip(products, archive.prefetch_products(products)):
                        curve = load_curve(path, product, tic)
                        output = folder / f"sector-{int(product['sequence_number'])}.npz"
                        np.savez_compressed(output, **{k: curve[k] for k in ('time', 'flux', 'raw', 'sector', 'error')})
                        inputs.append({'file': output.name, 'sha256': hashlib.sha256(output.read_bytes()).hexdigest(),
                                       'product': product, 'metadata': curve['metadata']})
                    write(manifest, inputs)
                case.update(state='retrieved', inputs=json.loads(manifest.read_text()))
            else:
                inputs = json.loads(manifest.read_text())
                curves = []
                for source in inputs:
                    path = folder / source['file']
                    if hashlib.sha256(path.read_bytes()).hexdigest() != source['sha256']:
                        raise ValueError('Input checksum mismatch')
                    with np.load(path, allow_pickle=False) as c:
                        curves.append({k: c[k] for k in ('time', 'flux', 'raw', 'sector', 'error')})
                t, f, raw, sectors = (np.concatenate([c[k] for c in curves]) for k in ('time', 'flux', 'raw', 'sector'))
                exposure = np.concatenate([np.full(len(c['time']), s['metadata']['cadence_seconds']) for c, s in zip(curves, inputs)])
                signals = hunt.mask_signals(tic, data, (float(t.min()), float(t.max())))
                binary = data['binaries'][tic]
                def run(flux, sap):
                    return hunt.analyze(t, flux, sap, sectors, signals, binary['period_days'])
                baseline = run(f, raw)
                inverted = run(2 - f, 2 - raw)
                case.update(state='complete', inputs=inputs, masked_fraction=baseline['masked_fraction'],
                            baseline=baseline['dips'], inverted=inverted['dips'], trials=[])
                rng = np.random.default_rng(int(hashlib.sha256(tic.encode()).hexdigest()[:8], 16))
                for depth in (2000, 8000):
                    for duration in (4, 12):
                        for location in ('random', 'eclipse'):
                            mid = float(rng.uniform(t.min() + 1, t.max() - 1))
                            if args.timing == 'observed':
                                mid = float(rng.choice(t))
                            if location == 'eclipse':
                                mid = binary['epoch_btjd'] + round((mid - binary['epoch_btjd']) / binary['period_days']) * binary['period_days']
                            truth = {'period': max(10000., 3 * float(t.max() - t.min())), 'epoch_bjd_tdb': mid + 2457000,
                                     'duration_hours': duration, 'depth_ppm': depth, 'impact': .3}
                            curve = SimpleNamespace(time=t + 2457000 - TIME_OFFSET, band=np.full(len(t), 'TESS'), exposure=exposure)
                            model = transit_model(curve, truth)
                            result = run(f * model, raw * model)
                            near = [d for d in result['dips'] if abs(d['mid_btjd'] - mid) < duration / 48]
                            inside = np.abs(t - mid) < duration / 48
                            masked = hunt.known_windows(t, signals)
                            hours = min(hunt.DURATIONS_HOURS, key=lambda h: abs(h - duration))
                            window = next(w for w, choices in hunt.GROUPS if hours in choices)
                            product = baseline['products'][window]
                            scan = hunt.box_at(baseline['time'], product['residual'], baseline['segment'],
                                               product['sigma'], product['beta'], hours, np.array([mid]), step=baseline['step'])
                            expected_snr = depth / 1e6 / float(scan['error'][0]) if scan['covered'][0] else None
                            if expected_snr is not None and not np.isfinite(expected_snr):
                                expected_snr = None
                            case['trials'].append({'truth': truth, 'location': location, 'sampled_points': int(inside.sum()),
                                                   'masked_points': int((inside & masked).sum()), 'expected_box_snr': expected_snr,
                                                   'recovered': bool(near),
                                                   'unflagged': any(not d['flags'] for d in near), 'matched_dips': near})
        except Exception as exc:
            case['error'] = type(exc).__name__ + ': ' + str(exc)
        case.update(wall_seconds=time.monotonic() - started, cpu_seconds=time.process_time() - cpu)
        write(folder / ('retrieval.json' if args.retrieve_only else f'benchmark{suffix}.json'), case)
        outcome['cases'].append(case)
        write(root / ('retrieval-summary.json' if args.retrieve_only else f'benchmark-summary{suffix}.json'), outcome)
        print(tic, case['state'], round(case['wall_seconds'], 2), flush=True)


if __name__ == '__main__':
    main()
