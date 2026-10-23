#!/usr/bin/env python3
"""Compare public TESS browser proposals with native candidate measurements.

Select two development hosts per extraction pipeline from a frozen inventory,
without consulting outcomes or labels. Use one sector for the first host and up
to two for the second. Inputs, source hashes, failures and native fallback are
retained. This checks numerical parity, not population detection accuracy.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time
from unittest.mock import patch

import numpy as np
from app.discovery import archive, science, search_cache
from app.discovery.contribution_science import load_inputs, regenerate

ROOT = Path(__file__).resolve().parent.parent


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--replay-only', action='store_true', help='Recheck retained browser proposals against current native verification; preserve pinned inputs.')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if args.replay_only:
        return grade(args)
    hosts = json.loads(args.inventory.read_text())
    groups = {}
    for host in hosts:
        if host['partition'] != 'development' or not host['products']:
            continue
        pipeline = host['products'][-1]['provenance_name']
        group = groups.setdefault(pipeline, [])
        if len(group) < 2:
            group.append(host)
    selected = []
    for pipeline, group in groups.items():
        for index, host in enumerate(group):
            products = host['products'][-(index + 1):]
            selected.append({'tic': host['tic'], 'pipeline': pipeline, 'products': products, 'star': host['star']})
    # Freeze selection before any download or search and never import truth.
    selection = {'inventory_sha256': sha(args.inventory), 'selection': selected,
                 'method': 'First two development hosts per last-sector pipeline; one/two sectors. No outcomes inspected.'}
    (args.output / 'selection.json').write_text(json.dumps(selection, indent=2) + '\n')
    cases = []
    for item in selected:
        case = {'tic': item['tic'], 'pipeline': item['pipeline'], 'state': 'failed'}
        cases.append(case)
        try:
            curves = [science.load_curve(archive.download_product(p), p, item['tic']) for p in item['products']]
            options = {'period_min': .5, 'period_max': 15., 'trend_days': 2., 'mask_known': False,
                       'reference_sectors': [curves[-1]['metadata']['sector']], 'star': item['star']}
            metadata = {'schema': 1, 'target': item['tic'], 'options': options, 'star': item['star'],
                        'known': {'signals': [], 'checks': [{'source': 'PARITY TEST: labels withheld', 'status': 'checked'}]},
                        'curves': [curve['metadata'] for curve in curves]}
            path = args.output / f"inputs-{item['tic']}.npz"
            arrays = {f'{i}_{name}': curve[name] for i, curve in enumerate(curves)
                      for name in ('time', 'flux', 'raw', 'error', 'sector')}
            np.savez_compressed(path, metadata=np.asarray(json.dumps(metadata)), **arrays)
            case.update(state='prepared', input=str(path.resolve()), input_sha256=sha(path),
                        products=[c['metadata'] for c in curves])
        except (archive.ArchiveError, OSError, ValueError) as error:
            case['error'] = type(error).__name__ + ': ' + str(error)
    manifest = args.output / 'cases.json'
    manifest.write_text(json.dumps(cases, indent=2) + '\n')
    subprocess.run(['node', str(ROOT / 'scripts/test-discovery-browser-parity.mjs'),
                    str(manifest.resolve()), str((ROOT / 'public/browser').resolve()),
                    str((args.output / 'wasm-cache').resolve())], check=True, timeout=3600)
    grade(args)


def grade(args):
    cases = json.loads((args.output / 'cases.json').read_text())
    browser = json.loads((args.output / 'browser.json').read_text())
    for case in cases:
        if case['state'] != 'prepared':
            continue
        assert sha(Path(case['input'])) == case['input_sha256'], 'Pinned parity input changed.'
        proposed = next(item for item in browser if item['tic'] == case['tic'])
        curves, metadata = load_inputs(case['input'])
        start = time.monotonic()
        # Independent full native search; bypass shared caches in both paths.
        with patch.object(search_cache, 'cached_enhanced_search', lambda c, k, o, p, compute: compute(c, k, o, p)):
            expected = science.search(curves, metadata['known'], metadata['options'], lambda *_: None)
        native_seconds = time.monotonic() - start
        actual, verification = regenerate(curves, metadata, [proposed['trace'], proposed['trace']], seed=319)
        assert actual['candidates'] == expected['candidates'], case['tic']
        np.testing.assert_array_equal(actual['csv_data'], expected['csv_data'])
        for lane in expected['lane_data']:
            np.testing.assert_array_equal(actual['lane_data'][lane]['rows'], expected['lane_data'][lane]['rows'])
        case.update(state='passed', native_seconds=native_seconds, browser_seconds=proposed['seconds'],
                    full_native_fallback=verification['full_native_audit'],
                    verification=verification,
                    candidate_measurements_bitwise_identical=True, canonical_cadences_bitwise_identical=True)
        print(json.dumps({k: case[k] for k in ['tic', 'pipeline', 'state', 'full_native_fallback']}), flush=True)
    report = {'selection_sha256': sha(args.output / 'selection.json'), 'cases': cases,
              'scope': 'Numerical parity, not detection accuracy; Node WASM plus separate real Chromium lifecycle tests.'}
    (args.output / 'results.json').write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
    assert all(case['state'] == 'passed' for case in cases), 'Some selected cases did not complete.'


if __name__ == '__main__':
    main()
