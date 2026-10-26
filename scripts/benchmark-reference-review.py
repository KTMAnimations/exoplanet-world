#!/usr/bin/env python3
"""Replay an immutable reference-scope cohort in an isolated work directory.

Input plan.json lists every host/job and the SHA-256 of its retained files.
Missing photons may be restored only by the production hash-pinned FITS repair.
All attempts and unattempted cases remain in the report. This measures review
coverage and work admission, not planet yield, prevalence or field precision.
"""
from __future__ import annotations

import argparse
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import resource
import shutil
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services' / 'worker'))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cache', type=Path, help='Optional existing public FITS cache; bytes are copied and checked by the repair')
    parser.add_argument('--seconds', type=int, default=7200)
    parser.add_argument('--cpu-seconds', type=int, default=3600)
    args = parser.parse_args()
    source, output = args.inputs.resolve(), args.output.resolve()
    if source == output or source in output.parents or output in source.parents:
        parser.error('Inputs and output must be separate directories.')
    if min(args.seconds, args.cpu_seconds) <= 0:
        parser.error('Budgets must be positive.')
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Never inherit a live service work root or credential-backed database.
    os.environ.update(EXOPLANET_WORLD_WORK_ROOT=str(output / 'runtime'), EXOW_ROOT=str(output),
                      EXORELAY_WORK_ROOT=str(output / 'runtime'), MPLBACKEND='Agg')
    os.environ.pop('DATABASE_URL', None)
    from app.discovery.archive import atomic_json, root
    from app.discovery.cadence import read_table
    from app.discovery.covariance.pipeline import apply_saved, VERSION
    from app.discovery.evidence import snapshot_source
    from app.discovery.investigations import automatic_candidates, eligible
    from app.discovery.reports import json_numbers
    from app.discovery.science import same_signal

    plan = json.loads((source / 'plan.json').read_text())
    provenance = snapshot_source(output, {})
    identity = {'plan_sha256': digest(source / 'plan.json'), 'source_sha256': provenance['sha256'],
                'runner_sha256': digest(Path(__file__)),
                'policy': VERSION, 'software': {name: version(name) for name in ('numpy', 'scipy', 'astropy', 'lightkurve', 'celerite2')}}
    path = output / 'campaign.json'
    report = json.loads(path.read_text()) if path.exists() else {**identity, 'cases': []}
    if any(report.get(k) != v for k, v in identity.items()):
        parser.error('Resume requires identical source, software and frozen inputs; choose a new output directory.')
    if args.cache:
        cache = root() / 'cache'; cache.mkdir(exist_ok=True)
        for file in args.cache.glob('*.fits'):
            if len(file.stem) == 64 and not (cache / file.name).exists():
                shutil.copyfile(file, cache / file.name)
    done = {row['job'] for row in report['cases']}
    started, cpu = time.monotonic(), time.process_time()
    for case in plan['cases']:
        if case['job'] in done:
            continue
        if time.monotonic() - started >= args.seconds or time.process_time() - cpu >= args.cpu_seconds:
            break
        record = {'tic': case['tic'], 'job': case['job'], 'status': 'failed'}
        wall, cp = time.monotonic(), time.process_time()
        try:
            # Case paths and filenames come from a captured manifest, never a
            # production path. Validate before reading or copying any bytes.
            if Path(case['job']).name != case['job'] or not case['tic'].isdigit():
                raise ValueError('Invalid case identity')
            directory = output / 'jobs' / case['job']; directory.mkdir(parents=True, exist_ok=True)
            for name, expected in case['files'].items():
                if Path(name).name != name or not (name == 'job.json' or name == f"result-{case['tic']}.json"
                                                   or name.startswith(f"curve-{case['tic']}") and name.endswith(('.npz', '.csv', '.meta.json'))):
                    raise ValueError('Invalid scientific input filename')
                original = source / case['job'] / name
                if digest(original) != expected['sha256'] or original.stat().st_size != expected['bytes']:
                    raise ValueError('Captured input failed integrity verification')
                shutil.copyfile(original, directory / name)
            result_path = directory / f"result-{case['tic']}.json"
            original_bytes = result_path.read_bytes()
            before = json.loads(original_bytes); result = json.loads(original_bytes)
            request = json.loads((directory / 'job.json').read_text())
            old_ranks = {c['rank'] for c in before['candidates']}
            apply_saved(directory, result, request)
            # Only the model's annotation may change an existing assessment.
            native = [{k: v for k, v in c.items() if k != 'covariance_review'} for c in result['candidates'] if c['rank'] in old_ranks]
            expected = [{k: v for k, v in c.items() if k != 'covariance_review'} for c in before['candidates']]
            if native != expected:
                raise ValueError('Original native evidence changed')
            photons = read_table(directory / f"curve-{case['tic']}-covariance.npz")['time_btjd']
            added = [c for c in result['candidates'] if c['rank'] not in old_ranks]
            alerts = [c for c in added if c.get('covariance_review', {}).get('alert') is True]
            record.update(status=result['covariance_review']['state'], review=result['covariance_review'],
                new_hypotheses=len(added), new_raw_alerts=len(alerts),
                new_detected_sequences=sum(not any(same_signal(c, n, photons) for n in before['candidates']) for c in alerts),
                old_work_units=sum(eligible(before, c) for c in automatic_candidates(directory, before)),
                new_work_units=sum(eligible(result, c) for c in automatic_candidates(directory, result)),
                original_evidence_preserved=True)
            (directory / 'original-result.json').write_bytes(original_bytes)
            atomic_json(result_path, json_numbers(result))
        except Exception as exc:
            record.update(error=type(exc).__name__ + ': ' + str(exc))
        record.update(wall_seconds=time.monotonic()-wall, cpu_seconds=time.process_time()-cp)
        report['cases'].append(json_numbers(record)); done.add(case['job'])
        report.update(unattempted_jobs=[c['job'] for c in plan['cases'] if c['job'] not in done],
                      wall_seconds=sum(c['wall_seconds'] for c in report['cases']),
                      cpu_seconds=sum(c['cpu_seconds'] for c in report['cases']),
                      peak_rss_native_units=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                      interpretation='All-attempt operational reference review. Unknown triggers are not discoveries or field precision.',
                      planets_established=0)
        atomic_json(path, report)
        print(f"{len(done)}/{len(plan['cases'])} TIC {case['tic']}: {record['status']}", flush=True)


if __name__ == '__main__':
    main()
