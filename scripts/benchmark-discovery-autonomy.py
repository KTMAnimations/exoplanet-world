#!/usr/bin/env python3
"""Frozen-snapshot triage comparison and bounded autonomous real-data campaign.

Never connects to a production work root. All attempts, including timeouts and
partial reports, remain in the denominator. This is an operational/regression
pilot, not an independent estimate of planet yield or field precision.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import sys
import time
import types

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services' / 'worker'))
BASELINE = '94a4fa9ea458824684afe2423a2445850758c0fe'


def inputs(args):
    state = json.loads((args.inputs / 'state.json').read_text())
    raw = lambda digest: (args.inputs / 'sources' / f'{digest}.csv').read_bytes()
    sources = [(s['run'], raw(s['sha256'])) for s in state['sources']]
    return state, sources, raw(state['toi_catalog']['sha256']), raw(state['planet_catalog']['sha256']), json.loads((args.inputs / 'positions.json').read_text())


def audit(args):
    from app.discovery import second_look as sl
    from app.discovery.archive import atomic_json
    state, sources, toi, planets, positions = inputs(args)
    original = subprocess.check_output(['git', 'show', f'{BASELINE}:services/worker/app/discovery/second_look.py'], cwd=ROOT)
    (args.output / 'baseline-second-look.py').write_bytes(original)
    old = types.ModuleType('app.discovery.second_look_baseline')
    old.__package__ = 'app.discovery'
    exec(compile(original, str(args.output / 'baseline-second-look.py'), 'exec'), old.__dict__)
    summaries, hidden = {}, {}
    for name, module in [('baseline', old), ('experiment', sl)]:
        counts, validation = module.build(sources, toi, args.output / f'{name}.sqlite3', planets, positions)
        summaries[name] = {'counts': counts, 'validation': validation}
        hidden[name] = []
        known, _ = module._known(toi, planets)
        for run, data in sources:
            for row in csv.DictReader(line for line in io.StringIO(data.decode('utf-8-sig')) if not line.startswith('#')):
                tic = module.tic_id(row['ticid'])
                match = next((t for t in known.get(tic, []) if t['disposition'] in {'CP', 'KP'} and module._period_match(module._value(row, 'tce_period'), [t['period']])), None)
                if match and module.triage(row)['hidden']:
                    hidden[name].append({'tic': tic, 'tceid': row['tceid'], 'toi': match['toi'],
                                         'tags': module.triage(row)['tags']})
    report = {'baseline_sha': BASELINE, 'input_sources': state['sources'], 'catalogs': [state['toi_catalog'], state['planet_catalog']],
              'endpoint': 'Triage exclusions and labeled reference hide losses, not detections or field precision',
              'validation_status': 'Previously inspected development/regression snapshot',
              'arms': summaries, 'individual_hidden_planet_associations': hidden,
              'detection_algorithm_changed': False, 'planet_discoveries_established': 0}
    atomic_json(args.output / 'comparison.json', report)
    print(json.dumps({k: {'hidden': v['counts']['hidden'], 'categories': v['counts']['categories'],
                         'hidden_planet_associations': sum(s['planets_hidden'] for s in v['validation'].values())} for k, v in summaries.items()}), flush=True)


def campaign(args):
    from app.discovery import autonomous as auto, investigations as inv, second_look as sl, survey
    from app.discovery.archive import atomic_json, root
    from app.discovery.manager import DiscoveryManager, SHARED_OWNER
    state, sources, toi, planets, positions = inputs(args)
    counts, validation = sl.build(sources, toi, sl.folder() / 'signals.sqlite3', planets, positions)
    atomic_json(sl.folder() / 'state.json', {**state, 'counts': counts, 'validation': validation, 'triage_version': sl.TRIAGE_VERSION})
    manager = DiscoveryManager()
    survey.control(manager, SHARED_OWNER, 'start')
    with sl._signals() as db:
        items = [sl.public_signal(row) for row in db.execute(f"select {sl.COLUMNS} from signals where status='rejected'")]
    env = {**os.environ, 'PYTHONPATH': str(ROOT / 'services' / 'worker'),
           'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1', 'MKL_NUM_THREADS': '1'}
    if args.rubin_token_file:
        env['RSP_TOKEN'] = args.rubin_token_file.read_text().strip()
    manifest = args.output / 'campaign.json'
    attempts = json.loads(manifest.read_text()).get('attempts', []) if manifest.exists() else []
    resumed = set()
    deadline = time.monotonic() + args.seconds
    for _ in range(args.limit):
        if time.monotonic() >= deadline:
            break
        if args.command == 'resume':
            waiting = [r for r in inv.visible(SHARED_OWNER) if r.get('selection') and r['id'] not in resumed
                       and r['state'] == 'queued' and not r.get('job_id')]
            if not waiting:
                break
            record = min(waiting, key=lambda r: r['created_at'])
            resumed.add(record['id'])
            selected = record['selection']
            item, _ = sl.get(SHARED_OWNER, selected['signal_id'])
            record.update(retry_at=0, refresh_catalogs=True)
            atomic_json(inv.path_for(SHARED_OWNER, record['id']), record)
        else:
            proposal = auto.selection(items, inv.visible(SHARED_OWNER), time.time())
            if not proposal:
                break
            item, selected = proposal
            _, raw = sl.get(SHARED_OWNER, item['id'])
            record = inv.create_seeded(manager, SHARED_OWNER, sl.seed(item, raw), automatic=True, selection=selected)
        inv.maintain(manager)
        record = inv.read(SHARED_OWNER, record['id'])
        if not record.get('job_id'):
            break
        job = manager.read(SHARED_OWNER, record['job_id'])
        directory = manager.directory(SHARED_OWNER, job['id'])
        started, usage = time.monotonic(), resource.getrusage(resource.RUSAGE_CHILDREN)
        attempt = {'tic': item['tic'], 'tceid': item['tceid'], 'investigation': record['id'], 'job': job['id'],
                   'selection': selected, 'directory': str(directory), 'status': 'running'}
        attempts.append(attempt)
        atomic_json(manifest, {'attempts': attempts, 'budget_seconds': args.seconds, 'new_planets_established': 0})
        print(f"Investigating TIC {item['tic']} signal {item['planet']} ({selected['lane']})", flush=True)
        timed_out = False
        with (directory / 'campaign-process.log').open('a') as log:
            process = subprocess.Popen([sys.executable, '-m', 'app.discovery.process', str(directory)],
                                       cwd=ROOT, env=env, stdout=log, stderr=log, start_new_session=True)
            try:
                process.wait(timeout=min(args.per_job_seconds, max(1, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                from app.discovery.execution import terminate
                terminate(process)
                timed_out = True
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        outcome = json.loads((directory / 'outcome.json').read_text()) if (directory / 'outcome.json').exists() else {
            'state': 'failed', 'message': 'Campaign active-time budget reached; partial evidence retained.' if timed_out else 'Process failed; partial evidence retained.'}
        job.update(outcome, completed_at=time.time(), active_seconds=time.monotonic() - started)
        atomic_json(directory / 'job.json', job)
        inv.maintain(manager)
        report = json.loads((directory / 'investigation.json').read_text()) if (directory / 'investigation.json').exists() else {}
        attempt.update(status=outcome['state'], wall_seconds=time.monotonic() - started,
                       cpu_seconds=(after.ru_utime + after.ru_stime) - (usage.ru_utime + usage.ru_stime),
                       timed_out=timed_out, science_state=report.get('science_state'), issue=report.get('issue'),
                       bytes=sum(p.stat().st_size for p in directory.rglob('*') if p.is_file()))
        atomic_json(manifest, {'attempts': attempts, 'budget_seconds': args.seconds, 'new_planets_established': 0,
                              'limitation': 'Operational pilot on previously inspected catalog data; not population validation.'})
        print(json.dumps({k: v for k, v in attempt.items() if k in {'tic', 'status', 'wall_seconds', 'cpu_seconds', 'science_state', 'issue'}}), flush=True)


def dossiers(args):
    """Apply the current reporting policy without overwriting original evidence.

    An archive interpretation made at another ephemeris is marked stale. It is
    never represented as a freshly executed archive check or another observation.
    """
    import numpy as np
    from app.discovery.archive import atomic_json
    from app.discovery.archive_checks import ephemeris
    from app.discovery.cadence import read_table
    from app.discovery.catalog_candidates import timing_assessment
    from app.discovery.investigation_science import summarize
    manifest = json.loads((args.output / 'campaign.json').read_text())
    latest = {a['tic']: a for a in manifest['attempts']}
    output = args.output / 'dossiers'
    output.mkdir(exist_ok=True)
    index = []
    for tic, attempt in latest.items():
        directory = Path(attempt['directory'])
        path = directory / f'result-{tic}.json'
        if not path.exists():
            index.append({'tic': tic, 'status': 'no_measurements', 'attempt': attempt})
            continue
        result = json.loads(path.read_text())
        candidate = result['candidates'][0]
        report_path = directory / 'investigation.json'
        original = json.loads(report_path.read_text()) if report_path.exists() else {}
        curves = []
        curve_path = directory / f'curve-{tic}.npz'
        if curve_path.exists():
            data = read_table(curve_path)
            curves = [{'time': data['time_btjd'][data['sector'] == sector], 'metadata': {'sector': int(sector)}}
                      for sector in np.unique(data['sector'])]
        if result.get('ephemeris_fit') and curves:
            result['catalog_timing'] = timing_assessment(result['candidate_source'], curves, result['ephemeris_fit'])
        archive_path = directory / 'archive-checks.json'
        archive = json.loads(archive_path.read_text()) if archive_path.exists() else {'rows': []}
        current = ephemeris(result, candidate)
        stale = bool(archive.get('ephemeris') and archive['ephemeris'] != current)
        if stale:
            archive = {'rows': [{**r, 'status': 'not_evaluated',
                'finding': 'Earlier archive interpretation used a different timing hypothesis; reanalysis required.'}
                for r in archive.get('rows', [])]}
        summary = summarize(result, candidate, original.get('pixels', {'status': 'unavailable', 'finding': 'No source evidence'}),
                            original.get('validation', {}), archive)
        value = {'tic': tic, 'selection': attempt['selection'], 'summary': summary,
                 'catalog_timing': result.get('catalog_timing'), 'candidate': candidate,
                 'original_report': str(report_path), 'original_report_sha256': hashlib.sha256(report_path.read_bytes()).hexdigest() if report_path.exists() else None,
                 'original_result': str(path), 'original_result_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                 'archive_interpretation_stale': stale, 'measured_sectors': [p['sector'] for p in result['products']],
                 'unexamined_sectors': result.get('unexamined_sectors', []), 'input_errors': result.get('input_errors', []),
                 'interpretation': 'Current-policy derived audit. Original reports and measured photons are unchanged. No fresh archive query was executed.'}
        atomic_json(output / f'TIC-{tic}.json', value)
        lines = [f'# TIC {tic} — public SPOC TCE', '',
                 f"Selection: {attempt['selection']['lane']}. Scientific state: **{summary['science_state']}**.", '',
                 'This is an investigation of a public signal, not a newly detected or confirmed planet.', '',
                 f"Period: {candidate['period_days']:.8f} d; duration: {candidate['duration_hours']:.4f} h; measured depth: {candidate.get('depth_ppm')} ppm.",
                 f"Measured sectors: {value['measured_sectors']}. Unexamined sectors: {value['unexamined_sectors']}.", '',
                 f"Finding: {summary['issue']}", '']
        lines += [f"- {row['label']}: {row['status']} — {row['finding']}" for row in summary['checks']]
        lines += ['', f"Follow-up timing: {summary['followup_plan'].get('reason') or 'Conditional BJD_TDB windows are in the JSON dossier.'}",
                  '', 'The complete earlier measurements, hypotheses and provenance remain in the original files:', '',
                  f'- [Original report]({report_path})', f'- [Original measurements]({path})', f'- [Current-policy audit]({output / f"TIC-{tic}.json"})',
                  '', 'Archive interpretations at a different timing hypothesis are marked stale; this audit does not claim to rerun them.']
        (output / f'TIC-{tic}.md').write_text('\n'.join(lines) + '\n')
        index.append({'tic': tic, 'science_state': summary['science_state'], 'archive_interpretation_stale': stale,
                      'dossier': str(output / f'TIC-{tic}.md')})
    atomic_json(output / 'index.json', {'signals': index, 'planet_discoveries_established': 0})
    print(json.dumps(index), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['audit', 'campaign', 'resume', 'dossiers'])
    parser.add_argument('--inputs', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--limit', type=int, choices=range(1, 5), default=4)
    parser.add_argument('--seconds', type=int, default=1800)
    parser.add_argument('--per-job-seconds', type=int, default=360)
    parser.add_argument('--rubin-token-file', type=Path)
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    os.environ['EXOPLANET_WORLD_WORK_ROOT'] = str(args.output / 'work')
    os.environ['EXORELAY_WORK_ROOT'] = str(args.output / 'work')
    if args.command == 'audit':
        audit(args)
    elif args.command == 'dossiers':
        dossiers(args)
    else:
        campaign(args)


if __name__ == '__main__':
    main()
