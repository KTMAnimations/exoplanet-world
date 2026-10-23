#!/usr/bin/env python3
"""Replay retained bundles without publication; set EXOPLANET_WORLD_WORK_ROOT."""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/worker'))
from app.discovery import remote_bundle
from app.discovery.cadence import read_table  # Warm NumPy imports before timing.

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('packages', type=Path, nargs='+')
parser.add_argument('--reference', required=True, help='Trusted Git revision before validation caching')
parser.add_argument('--output', type=Path, required=True)
args = parser.parse_args()
rows = []
with tempfile.TemporaryDirectory(prefix='discovery-sync-replay-') as folder:
    original = Path(folder) / 'original.py'
    original.write_bytes(subprocess.check_output(['git', 'show',
        f'{args.reference}:services/worker/app/discovery/remote_bundle.py']))
    spec = importlib.util.spec_from_file_location('app.discovery._reference_bundle', original)
    upstream = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(upstream)
    for index, package in enumerate(args.packages):
        with zipfile.ZipFile(package) as archive:
            manifest = json.loads(archive.read('manifest.json'))
        job = json.loads(package.with_name('job.json').read_text())
        job['remote_execution'] = {'protocol': manifest['protocol']}
        remote_bundle._catalog_validation.clear()
        timings, outcomes, evidence = [], [], []
        for run, module in enumerate((upstream, remote_bundle, remote_bundle)):
            staging = Path(folder) / f'stage-{index}-{run}'
            staging.mkdir()
            start = time.process_time()
            outcomes.append(module.validate(package, staging, job, manifest['attempt']))
            timings.append(time.process_time() - start)
            evidence.append({str(path.relative_to(staging)): remote_bundle.digest(path)
                             for path in staging.rglob('*') if path.is_file()})
        assert outcomes[0] == outcomes[1] == outcomes[2]
        assert evidence[0] == evidence[1] == evidence[2]
        row = {'job': job['id'], 'archive_sha256': remote_bundle.digest(package),
               'catalog_bytes': sum(v['size'] for n, v in manifest['files'].items() if n.startswith('catalogs/')),
               'upstream_cpu_seconds': timings[0], 'cold_cpu_seconds': timings[1],
               'warm_cpu_seconds': timings[2], 'exact_files_and_outcomes': True}
        rows.append(row)
        print(json.dumps(row), flush=True)
args.output.write_text(json.dumps({'scope': 'Identical retained package validation; imports warmed before timing. '
    'Cached validation still hashes every input byte and checks dependencies.',
    'reference': args.reference, 'cases': rows}, indent=2) + '\n')
