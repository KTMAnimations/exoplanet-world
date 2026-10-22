#!/usr/bin/env python3
"""Prepare a public reference corpus and run bounded, resumable local blind tests.

No application queues/accounts are used. Catalog labels and ephemerides stay in
the parent grader. Each child runs the production search, vetting and follow-up.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services' / 'worker'))
spec = importlib.util.spec_from_file_location('pilot', ROOT / 'scripts/benchmark-discovery.py')
pilot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pilot)
VERSION = 2
SEED = 'discovery-corpus-20261022-v1'
QUERIES = {
    'confirmed': 'select pl_name,tic_id,pl_orbper,pl_tranmid,pl_trandur,pl_trandep,pl_rade,sy_tmag,sy_pnum,disc_facility from pscomppars where tran_flag=1 and tic_id is not null',
    'toi': 'select toi,tid,tfopwg_disp,pl_orbper,pl_tranmid,pl_trandurh,pl_trandep,pl_rade from toi',
}
LIMITATIONS = [
    'Catalog-selected sample, not sky-wide completeness or reliability.',
    'Planet candidates have unknown labels and never count as positive/negative ground truth.',
    'One earliest sector from the preferred available extraction per host; no favorable-sector selection.',
    'Period/epoch agreement, retention, source attribution and novelty are separate endpoints; historical ephemerides can drift.',
    'False-positive labels apply to the matched signal, not every signal around that star.',
    'Host-level validation split; sectors of one host never cross partitions.',
    'Pixel/source validation and statistical planet validation are outside this experiment.',
]


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def finite(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def partition(tic):
    # Previously examined pilot hosts cannot become untouched validation data.
    if tic in {t for t, _ in pilot.CASES}:
        return 'development'
    return 'validation' if int(digest(SEED + ':' + tic)[:8], 16) % 2 else 'development'


def make_hosts(confirmed, toi):
    hosts = {}
    def host(tic):
        return hosts.setdefault(tic, {'tic': tic, 'partition': partition(tic), 'references': [], 'has_toi': False})
    for row in confirmed:
        tic = str(row['tic_id']).removeprefix('TIC').strip()
        if not tic.isdigit():
            continue
        ref = {**row, 'label': 'confirmed', 'source': 'NASA pscomppars',
               'depth_ppm': row['pl_trandep'] * 10000 if finite(row.get('pl_trandep')) else None}
        host(tic)['references'].append(ref)
    for row in toi:
        tic = str(row['tid'])
        h = host(tic)
        h['has_toi'] = True
        p = row.get('pl_orbper')
        # Same host+period in both catalogs is one positive reference. No alias
        # deduplication: a half-period false positive remains a separate label.
        if finite(p) and p > 0 and any(finite(r.get('pl_orbper')) and abs(r['pl_orbper'] / p - 1) < .001 for r in h['references']):
            continue
        disposition = row.get('tfopwg_disp')
        label = {'CP': 'confirmed', 'KP': 'confirmed', 'FP': 'false-positive', 'FA': 'false-alarm'}.get(disposition, 'candidate')
        if label == 'confirmed' and any(r['source'] == 'NASA pscomppars' for r in h['references']):
            # A different TOI ephemeris may be a stale alias of a canonical
            # planet (not an additional planet). Resolve identity before grading.
            label = 'catalog-conflict'
        h['references'].append({'pl_name': 'TOI-' + str(row['toi']), 'tic_id': 'TIC ' + tic,
            'pl_orbper': p, 'pl_tranmid': row.get('pl_tranmid'), 'pl_trandur': row.get('pl_trandurh'),
            'depth_ppm': row.get('pl_trandep'), 'pl_rade': row.get('pl_rade'),
            'label': label, 'disposition': disposition, 'source': 'NASA TOI'})
    for h in hosts.values():
        positive = [r for r in h['references'] if r['label'] == 'confirmed']
        if len(positive) > 1:
            h['stratum'] = 'confirmed-multiple'
        elif positive:
            r = positive[0]
            h['stratum'] = ('confirmed-long' if finite(r.get('pl_orbper')) and r['pl_orbper'] >= 8
                            else 'confirmed-shallow' if finite(r.get('depth_ppm')) and r['depth_ppm'] < 1000
                            else 'confirmed-other')
        else:
            h['stratum'] = next((label for label in ('false-positive', 'false-alarm')
                                 if any(r['label'] == label for r in h['references'])), 'candidate')
    return sorted(hosts.values(), key=lambda h: int(h['tic']))


def prepare(args):
    import requests
    args.output.mkdir(parents=True, exist_ok=False)
    snapshots = {}
    for name, query in QUERIES.items():
        if args.snapshots:
            snapshot = read(args.snapshots / (name + '.json'))
            if snapshot.get('query') != query:
                raise ValueError('Snapshot query does not match the recorded corpus definition')
        else:
            response = requests.get('https://exoplanetarchive.ipac.caltech.edu/TAP/sync',
                                    params={'query': query, 'format': 'json'}, timeout=60)
            response.raise_for_status()
            snapshot = {'url': response.url, 'query': query, 'retrieved_at': datetime.now(timezone.utc).isoformat(),
                        'sha256': hashlib.sha256(response.content).hexdigest(), 'rows': response.json()}
        pilot.write(args.output / (name + '.json'), snapshot)
        snapshots[name] = snapshot
    corpus = {'version': VERSION, 'seed': SEED, 'sources': {k: {a: v[a] for a in ('url', 'retrieved_at', 'sha256')} for k, v in snapshots.items()},
              'source_counts': {k: len(v['rows']) for k, v in snapshots.items()},
              'hosts': make_hosts(snapshots['confirmed']['rows'], snapshots['toi']['rows']), 'limitations': LIMITATIONS}
    pilot.write(args.output / 'corpus.json', corpus)
    print(json.dumps({'sources': corpus['source_counts'], 'unique_hosts': len(corpus['hosts']),
                      'strata': dict(Counter(h['stratum'] for h in corpus['hosts']))}), flush=True)


def select_hosts(corpus, per_group, all_hosts=False, include_candidates=False, partitions='all'):
    groups = defaultdict(list)
    for h in corpus['hosts']:
        if partitions != 'all' and h['partition'] != partitions:
            continue
        if h['stratum'] == 'candidate' and not include_candidates:
            continue
        # The first pilot targets TESS-listed, in-range references. --all keeps
        # the wider catalog, including out-of-scope/non-TESS-detectable objects.
        label = 'confirmed' if h['stratum'].startswith('confirmed-') else h['stratum']
        if not all_hosts and (not h['has_toi'] or not any(r['label'] == label and finite(r.get('pl_orbper')) and .5 <= r['pl_orbper'] <= 15 for r in h['references'])):
            continue
        if not all_hosts and h['tic'] in {t for t, _ in pilot.CASES}:
            continue
        groups[(h['partition'], h['stratum'])].append(h)
    result = []
    for key in sorted(groups):
        ordered = sorted(groups[key], key=lambda h: digest(SEED + ':order:' + h['tic']))
        result.extend(ordered if all_hosts else ordered[:per_group])
    return result


def code_hash():
    paths = [Path(__file__), ROOT / 'scripts/benchmark-discovery.py', *sorted((ROOT / 'services/worker/app/discovery').glob('*.py'))]
    return digest(''.join(str(p.relative_to(ROOT)) + hashlib.sha256(p.read_bytes()).hexdigest() for p in paths))


def footprint(path):
    total = 0
    for p in path.rglob('*'):
        try:
            if p.is_file():
                total += p.stat().st_size
        except FileNotFoundError:
            pass  # Another child may evict a disposable cached product.
    return total


def select_sector(tic):
    from app.discovery.archive import observations, valid_light_curve, SOURCES
    first = observations(tic, source='auto', size=500)
    pages = int(first.get('paging', {}).get('pagesFiltered', 1))
    if pages > 20:
        raise ValueError('Archive inventory exceeds 20-page benchmark bound')
    rows = first['data'][:]
    for page in range(2, pages + 1):
        rows.extend(observations(tic, source='auto', size=500, page=page)['data'])
    valid = [r for r in rows if valid_light_curve(r) and str(r['target_name']) == tic]
    if not valid:
        return None, rows
    preferred = min(valid, key=lambda r: (SOURCES.index(r['provenance_name']), int(r['sequence_number'])))
    return int(preferred['sequence_number']), rows


def grade_references(directory, host):
    import numpy as np
    tic = host['tic']
    refs = [r for r in host['references'] if finite(r.get('pl_orbper')) and r['pl_orbper'] > 0]
    summary = pilot.summarize_case(directory, tic, refs)
    if summary['state'] != 'complete':
        return summary
    coverage_files = sorted(directory.glob(f'coverage-{tic}-*.npz'))
    initial_sectors = {int(p['sector']) for p in summary.get('products', []) if p.get('sector') is not None}
    if initial_sectors:
        coverage_files = [p for p in coverage_files if int(p.stem.rsplit('-', 1)[-1]) in initial_sectors]
    if coverage_files:
        rows = []
        for path in coverage_files:
            with np.load(path, allow_pickle=False) as data:
                rows.append(np.asarray(data['time_btjd'], dtype=np.float64))
        times = np.unique(np.concatenate(rows))
        coverage_basis = 'archive_quality_times_before_search'
    else:
        # Historical files retain the quality-filtered archive timestamps. Do
        # not use included_in_search: it is a treatment-dependent final mask.
        data = np.atleast_1d(np.genfromtxt(directory / f'curve-{tic}.csv', delimiter=',', names=True))
        times = np.asarray(data['time_btjd'], dtype=np.float64)
        coverage_basis = 'legacy_retained_archive_times_without_search_mask'
    t = times + 2457000
    summary['coverage_basis'] = coverage_basis
    summary['coverage_times_sha256'] = hashlib.sha256(times.astype('<f8').tobytes()).hexdigest()
    request = read(directory / 'job.json') if (directory / 'job.json').exists() else pilot.SEARCH
    requested_range = [request.get('period_min', .5), request.get('period_max', 15)]
    summary['requested_period_days'] = requested_range
    for row, ref in zip(summary['planets'], refs):
        row.update(label=ref['label'], reference_source=ref['source'])
        epoch, duration = ref.get('pl_tranmid'), ref.get('pl_trandur')
        events = None
        if finite(epoch) and finite(duration) and duration > 0:
            n = np.rint((t - epoch) / ref['pl_orbper'])
            inside = np.abs(t - epoch - n * ref['pl_orbper']) < duration / 48
            _, counts = np.unique(n[inside], return_counts=True)
            events = int(np.sum(counts >= 2))
        row['covered_reference_events'] = events
        row['period_in_requested_range'] = requested_range[0] <= ref['pl_orbper'] <= requested_range[1]
        row['in_scope_with_two_events'] = row['period_in_requested_range'] and events is not None and events >= 2
        row['coverage_basis'] = coverage_basis
    # Catalog restoration is a separate identity experiment, not the blinded
    # detection/retention endpoint scored by this corpus.
    summary.pop('groups_with_catalog_restored', None)
    return summary


def execute(host, output, timeout, trend_days):
    tic = host['tic']
    folder = output / ('tic-' + tic)
    folder.mkdir(exist_ok=False)
    started = time.monotonic()
    summary = {'tic': tic, 'partition': host['partition'], 'stratum': host['stratum']}
    try:
        sector, inventory = select_sector(tic)
        pilot.write(folder / 'archive-inventory.json', {'rows': inventory, 'sector': sector,
                    'selection': 'Earliest sector from preferred available pipeline; independent of expected ephemeris'})
        summary['sector'] = sector
        if sector is None:
            summary.update(state='unavailable', reason='No supported public light curve')
        else:
            directory = folder / 'blind'
            env = {**os.environ, 'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1', 'MKL_NUM_THREADS': '1', 'NUMEXPR_NUM_THREADS': '1', 'MPLBACKEND': 'Agg'}
            with (folder / 'run.log').open('w') as log:
                try:
                    child = subprocess.run([sys.executable, str(output / 'implementation/scripts/benchmark-discovery.py'), '--output', str(directory), '--case', tic, str(sector), '--trend-days', str(trend_days)],
                                           env=env, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
                    summary['exit_code'] = child.returncode
                except subprocess.TimeoutExpired:
                    summary['exit_code'] = 'timeout'
            summary.update(grade_references(directory, host))
    except Exception as exc:
        summary.update(state='failed', reason=str(exc))
    summary['elapsed_seconds'] = round(time.monotonic() - started, 2)
    pilot.write(folder / 'summary.json', summary)
    return summary


def totals(cases):
    counts = defaultdict(Counter)
    for case in cases:
        for ref in case.get('planets', []):
            bucket = counts[case['partition'] + '/' + ref['label']]
            bucket['references'] += 1
            if not ref['in_scope_with_two_events']:
                bucket['outside_range_or_coverage'] += 1
                continue
            bucket['in_scope'] += 1
            bucket['period_recovered'] += int(ref.get('period_recovered', False))
            bucket['strict_recovery'] += int(ref['recovered'])
            bucket['alias_with_epoch_agreement'] += int(ref.get('alias') is not None and ref.get('epoch_consistent', False))
            for endpoint in ('retained', 'flux_passed'):
                bucket[endpoint] += int(ref.get('endpoints', {}).get(endpoint, False))
            # Unmatched signals cannot count as this known planet or false positive.
            if ref.get('rank') is not None:
                bucket[ref.get('group') or 'ungrouped'] += 1
            else:
                bucket['unmatched'] += 1
    return {k: dict(v) for k, v in sorted(counts.items())}


def comparison(args):
    """Same scorer and same FITS for both arms; preserve original run summaries."""
    plans = [read(p / 'plan.json') for p in (args.baseline, args.experiment)]
    if plans[0]['identity']['corpus_sha256'] != plans[1]['identity']['corpus_sha256']:
        raise ValueError('Comparisons require the same frozen reference corpus')
    if {h['tic'] for h in plans[0]['hosts']} != {h['tic'] for h in plans[1]['hosts']}:
        raise ValueError('Comparisons require the same preselected hosts')
    arms = []
    for folder, plan in zip((args.baseline, args.experiment), plans):
        report = read(folder / 'report.json')
        cases = deepcopy(report['cases'])
        hosts = {h['tic']: h for h in plan['hosts']}
        for case in cases:
            if case['state'] != 'complete':
                continue
            result = read(folder / ('tic-' + case['tic']) / 'blind' / ('result-' + case['tic'] + '.json'))
            refs = {r['pl_name']: r for r in hosts[case['tic']]['references']}
            for row in case['planets']:
                ref = refs[row['name']]
                if row['label'] == 'confirmed' and ref['source'] == 'NASA TOI' and any(r['source'] == 'NASA pscomppars' for r in refs.values()):
                    row['original_label'] = row['label']
                    row['label'] = 'catalog-conflict'
                    row['label_reason'] = 'Unmatched CP/KP ephemeris on a canonical confirmed host; identity unresolved'
                checks = []
                for signal in result.get('followup', {}).get('joint', {}).get('signals', []):
                    best = signal.get('best', {})
                    if not (finite(best.get('period_days')) and finite(best.get('epoch_btjd'))):
                        continue
                    score = pilot.grade_candidate({'period_days': best['period_days'], 'epoch_bjd_tdb': best['epoch_btjd'] + 2457000}, refs[row['name']])
                    if score['recovered']:
                        checks.append({'rank': signal['rank'], 'status': signal['status'], 'period_days': best['period_days']})
                row['joint_matches'] = checks
                row['joint_refined_recovery'] = any(c['status'] == 'refined' for c in checks)
        elapsed = [c['elapsed_seconds'] for c in cases]
        counts = totals(cases)
        for case in cases:
            for row in case.get('planets', []):
                if row['in_scope_with_two_events']:
                    bucket = counts[case['partition'] + '/' + row['label']]
                    bucket['joint_refined_recovery'] = bucket.get('joint_refined_recovery', 0) + int(row.get('joint_refined_recovery', False))
        arms.append({'identity': plan['identity'], 'search': plan['search'], 'states': report['states'],
                     'reference_counts': counts, 'elapsed_seconds': {'sum': sum(elapsed), 'median': statistics.median(elapsed) if elapsed else None},
                     'saved_bytes': footprint(folder), 'cases': cases})
    a, b = ({c['tic']: c for c in arm['cases']} for arm in arms)
    pairs = []
    for tic in sorted(a.keys() & b.keys()):
        x, y = a[tic], b[tic]
        same = x['state'] == y['state'] == 'complete' and x['sector'] == y['sector'] and [p['sha256'] for p in x['products']] == [p['sha256'] for p in y['products']]
        pairs.append({'tic': tic, 'same_scientific_inputs': same})
    output = {'version': VERSION, 'scorer_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'limitations': LIMITATIONS, 'pairs': pairs, 'baseline': arms[0], 'experiment': arms[1]}
    if args.output.exists():
        raise ValueError('Choose a new comparison filename; previous evidence is retained')
    pilot.write(args.output, output)
    print(json.dumps({'paired_identical_inputs': sum(p['same_scientific_inputs'] for p in pairs),
                      'baseline': arms[0]['reference_counts'], 'experiment': arms[1]['reference_counts']}), flush=True)


def run(args):
    corpus = read(args.corpus)
    output = args.output.resolve()
    identity = {'corpus_sha256': hashlib.sha256(args.corpus.read_bytes()).hexdigest(), 'code_sha256': code_hash(),
                'per_group': args.per_group, 'all': args.all, 'include_candidates': args.include_candidates,
                'partition': args.partition, 'trend_days': args.trend_days}
    if args.resume:
        plan = read(output / 'plan.json')
        if plan['identity'] != identity:
            raise ValueError('Corpus, code or selection changed. Use a new output directory for a new experiment.')
    else:
        output.mkdir(parents=True, exist_ok=False)
        plan = {'identity': identity, 'created_at': datetime.now(timezone.utc).isoformat(), 'search': {**pilot.SEARCH, 'trend_days': args.trend_days},
                'hosts': select_hosts(corpus, args.per_group, args.all, args.include_candidates, args.partition), 'limitations': LIMITATIONS}
        pilot.write(output / 'plan.json', plan)
        shutil.copy2(__file__, output / 'benchmark-corpus-source.py')
        shutil.copy2(ROOT / 'scripts/benchmark-discovery.py', output / 'benchmark-pilot-source.py')
        # Freeze the implementation for this experiment, including while other
        # work continues in the repository. Child processes never see labels.
        frozen = output / 'implementation'
        (frozen / 'scripts').mkdir(parents=True)
        shutil.copy2(ROOT / 'scripts/benchmark-discovery.py', frozen / 'scripts/benchmark-discovery.py')
        module = frozen / 'services/worker/app/discovery'
        module.mkdir(parents=True)
        (module.parent / '__init__.py').touch()
        for source in (ROOT / 'services/worker/app/discovery').glob('*.py'):
            shutil.copy2(source, module / source.name)
    os.environ['EXOPLANET_WORLD_WORK_ROOT' if 'EXOPLANET_WORLD_WORK_ROOT' in os.environ else 'EXORELAY_WORK_ROOT'] = str(output / 'work')
    cases = [read(p) for p in sorted(output.glob('tic-*/summary.json'))]
    done = {c['tic'] for c in cases}
    pending = [h for h in plan['hosts'] if h['tic'] not in done]
    # Interrupted work is retained as an attempt, never silently deleted.
    for h in pending:
        folder = output / ('tic-' + h['tic'])
        if folder.exists():
            folder.rename(output / ('interrupted-' + h['tic'] + '-' + str(time.time_ns())))
    started, submitted = time.monotonic(), 0
    stop_reason = None
    def save():
        pilot.write(output / 'report.json', {'identity': identity, 'planned_hosts': len(plan['hosts']),
            'completed_cases': len(cases), 'states': dict(Counter(c['state'] for c in cases)),
            'reference_counts': totals(cases), 'stop_reason': stop_reason, 'limitations': LIMITATIONS, 'cases': cases})
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        active = {}
        while pending or active:
            while pending and len(active) < args.workers and stop_reason is None:
                if submitted >= args.max_cases or time.monotonic() - started > args.minutes * 60:
                    stop_reason = 'Batch limit reached; resume to continue'
                    break
                reserve = (len(active) + 1) * 128 * 1024**2
                if footprint(output) + reserve > args.max_gib * 1024**3 or shutil.disk_usage(output).free < 5 * 1024**3 + reserve:
                    stop_reason = 'Storage limit reached; saved evidence retained'
                    break
                h = pending.pop(0)
                print('Starting', h['partition'], h['stratum'], 'TIC', h['tic'], flush=True)
                active[pool.submit(execute, h, output, args.timeout, args.trend_days)] = h
                submitted += 1
            if not active:
                break
            finished, _ = wait(active, return_when=FIRST_COMPLETED, timeout=30)
            for future in finished:
                active.pop(future)
                result = future.result()
                cases.append(result)
                save()
                print(json.dumps({k: result.get(k) for k in ('tic', 'sector', 'state', 'elapsed_seconds', 'planets')}), flush=True)
    save()
    print(json.dumps({'cases': len(cases), 'stop_reason': stop_reason, 'reference_counts': totals(cases)}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    prepare_parser = sub.add_parser('prepare')
    prepare_parser.add_argument('--output', type=Path, required=True)
    prepare_parser.add_argument('--snapshots', type=Path)
    runner = sub.add_parser('run')
    runner.add_argument('--corpus', type=Path, required=True)
    runner.add_argument('--output', type=Path, required=True)
    runner.add_argument('--resume', action='store_true')
    runner.add_argument('--per-group', type=int, default=2)
    runner.add_argument('--all', action='store_true', help='All catalog hosts, including outside current detection scope')
    runner.add_argument('--include-candidates', action='store_true', help='Exploratory screening; never scored as ground truth')
    runner.add_argument('--partition', choices=('development', 'validation', 'all'), default='all')
    runner.add_argument('--workers', type=int, choices=(1, 2), default=1)
    runner.add_argument('--max-cases', type=int, default=32)
    runner.add_argument('--minutes', type=int, default=30)
    runner.add_argument('--timeout', type=int, default=1200)
    runner.add_argument('--trend-days', type=float, default=2, help='Local experiment only; production settings are unchanged')
    runner.add_argument('--max-gib', type=float, default=2)
    comparer = sub.add_parser('compare')
    comparer.add_argument('--baseline', type=Path, required=True)
    comparer.add_argument('--experiment', type=Path, required=True)
    comparer.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'run' and min(args.per_group, args.max_cases, args.minutes, args.timeout, args.max_gib) <= 0:
        parser.error('Batch and storage limits must be positive')
    if args.command == 'run' and not .25 <= args.trend_days <= 10:
        parser.error('Detrending window must be between 0.25 and 10 days')
    {'prepare': prepare, 'run': run, 'compare': comparison}[args.command](args)


if __name__ == '__main__':
    main()
