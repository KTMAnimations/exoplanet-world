#!/usr/bin/env python3
"""Blind recovery/flagging experiment on a frozen public TOI roster.

Labels are held outside the search. Unreported stars are not certified negatives.
All signals of one TIC share a partition. Failures and unavailable inputs remain
in the roster denominator; observable coverage and algorithm scope are separate.
Run only against a dedicated temporary data directory, never application data.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import partial
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import time

SEED = 'discovery-catalog-blind-20261023-v1'
SEARCH = {'period_min': .5, 'period_max': 15., 'trend_days': 2., 'mask_known': False}
ROOT = Path(__file__).resolve().parent.parent
_CAPACITY_CHECK = {}
_RUN_NAME = 'baseline'
_REVIEW_POLICY = 'native'


def apply_review_policy(result, curves, options, policy):
    if policy == 'current-survey':
        from app.discovery.covariance.pipeline import apply
        apply(result, curves, {**options, 'survey': True, 'shared': True})
    elif policy != 'native':
        raise ValueError('Unknown benchmark review policy')


def retained_for_review(result, candidate, policy):
    if policy == 'native':
        return candidate.get('vetting', {}).get('status') != 'concern'
    if policy != 'current-survey':
        raise ValueError('Unknown benchmark review policy')
    from app.discovery.investigations import eligible
    from app.discovery.timing_refinement import selected_candidates
    selected = selected_candidates(result.get('candidates', []))
    return any(c['rank'] == candidate['rank'] for c in selected) and eligible(result, candidate)


class BenchmarkTimeout(BaseException):
    pass


def start_budget():
    import resource
    def exceeded(_signal, _frame):
        raise BenchmarkTimeout('Production-equivalent per-target CPU/wall budget exceeded')
    previous = (resource.getrlimit(resource.RLIMIT_CPU), signal.getsignal(signal.SIGALRM), signal.getsignal(signal.SIGXCPU))
    usage = resource.getrusage(resource.RUSAGE_SELF)
    resource.setrlimit(resource.RLIMIT_CPU, (int(usage.ru_utime + usage.ru_stime) + 900, previous[0][1]))
    signal.signal(signal.SIGXCPU, exceeded); signal.signal(signal.SIGALRM, exceeded)
    signal.setitimer(signal.ITIMER_REAL, 1200)
    return previous


def stop_budget(previous):
    import resource
    signal.setitimer(signal.ITIMER_REAL, 0)
    resource.setrlimit(resource.RLIMIT_CPU, previous[0])
    signal.signal(signal.SIGALRM, previous[1]); signal.signal(signal.SIGXCPU, previous[2])


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, prefix='.'+path.name+'-', delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(json.dumps(value, indent=2, allow_nan=False) + '\n')
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def partition(tic):
    value = int(digest((SEED + ':' + tic).encode())[:8], 16) % 10
    return 'development' if value < 6 else 'tuning' if value < 8 else 'sealed-test'


def capacity(root, reserve=32 * 1024**2):
    # Leave room for macOS, swap, source builds and the user's other work.
    if shutil.disk_usage(root).free < 20 * 1024**3 + reserve:
        raise RuntimeError('Temporary benchmark is waiting for free disk space.')
    now = time.monotonic()
    if now - _CAPACITY_CHECK.get('at', -1000) > 60:
        used = 0
        for path in root.rglob('*'):
            try:
                if path.is_file(): used += path.stat().st_size
            except FileNotFoundError:
                pass  # Another bounded-cache user may evict between listing and stat.
        _CAPACITY_CHECK.update(at=now, used=used)
    used = _CAPACITY_CHECK['used']
    if used + reserve > 80_000_000_000:
        raise RuntimeError('Temporary benchmark reached its authorized 80 GB cap.')


def roster(root):
    import requests
    path = root / 'toi-roster.json'
    if not path.is_file():
        response = requests.get('https://exoplanetarchive.ipac.caltech.edu/TAP/sync',
            params={'query': 'select * from toi', 'format': 'json'}, timeout=(10, 45))
        response.raise_for_status()
        rows = response.json()
        if not rows or any('tid' not in row or 'toi' not in row for row in rows):
            raise ValueError('NASA TOI roster schema is unavailable.')
        path.write_bytes(response.content)
        write(root / 'toi-roster-source.json', {'url': response.url,
            'sha256': digest(response.content), 'downloaded_at': time.time(), 'rows': len(rows)})
    rows = json.loads(path.read_text())
    grouped = defaultdict(list)
    for row in rows:
        grouped[str(int(row['tid']))].append(row)
    hosts = [{'tic': tic, 'partition': partition(tic), 'references': values}
             for tic, values in sorted(grouped.items(), key=lambda item: digest((SEED + ':order:' + item[0]).encode()))]
    write(root / 'roster-manifest.json', {'schema': 1, 'seed': SEED, 'catalog_sha256': digest(path.read_bytes()),
        'signals': len(rows), 'hosts': hosts, 'dispositions': dict(Counter(row.get('tfopwg_disp') for row in rows)),
        'policy': 'All roster entries retained. Labels/ephemerides are evaluation-only. Splits are by TIC.'})
    return hosts


def choose(hosts, limit, selected_partition):
    eligible = [host for host in hosts if selected_partition == 'all' or host['partition'] == selected_partition]
    if not limit:
        return eligible
    # Pilot samples are stratified without looking at flux or recovery outcomes.
    groups = {kind: [host for host in eligible if any(row.get('tfopwg_disp') == kind for row in host['references'])]
              for kind in ('CP', 'KP', 'PC', 'APC', 'FP', 'FA')}
    chosen = {}
    while len(chosen) < limit:
        advanced = False
        for rows in groups.values():
            while rows and rows[0]['tic'] in chosen:
                rows.pop(0)
            if rows and len(chosen) < limit:
                host = rows.pop(0)
                chosen[host['tic']] = host
                advanced = True
        if not advanced:
            break
    return list(chosen.values())


def prepare(root, hosts, sectors):
    from app.discovery import archive
    ids = [host['tic'] for host in hosts]
    products, stars = [], {}
    for offset in range(0, len(ids), 50):
        group = ids[offset:offset + 50]
        key = digest(json.dumps(group).encode())
        cached = root / 'catalogs' / (key + '.json')
        if cached.exists():
            rows = json.loads(cached.read_text())
        else:
            rows = []
            for page in range(1, 101):
                result = archive.mast('Mast.Caom.Filtered', {'columns': archive.COLUMNS, 'filters': [
                    {'paramName': 'target_name', 'values': group},
                    {'paramName': 'provenance_name', 'values': list(archive.SOURCES)}]}, page=page, size=10000)
                batch = result['data']
                rows.extend(batch)
                if len(batch) < 10000:
                    break
            else:
                raise RuntimeError('Product inventory exceeded its explicit page limit.')
            write(cached, rows)
        products.extend(rows)
        try:
            stars.update(archive.star_details(group))
        except (archive.ArchiveError, OSError, ValueError) as error:
            print('Stellar catalog incomplete:', type(error).__name__, flush=True)
    # Index once. A full-table scan for every TOI becomes quadratic at archive
    # scale, even though the actual selection for each host is small.
    by_tic = defaultdict(list)
    for product in products:
        if archive.valid_light_curve(product):
            by_tic[str(int(product['target_name']))].append(product)
    result = []
    for host in hosts:
        rows = by_tic.get(host['tic'], [])
        available = sorted({int(row['sequence_number']) for row in rows})
        selected = available[-sectors:]
        chosen = archive.select_manifest_products(rows, host['tic'], selected) if selected else []
        result.append({**host, 'products': chosen, 'available_sectors': available, 'selected_sectors': selected,
                       'omitted_sectors': [sector for sector in available if sector not in selected], 'star': stars.get(host['tic'], {})})
    return result


def download(root, item):
    from app.discovery import archive
    capacity(root)
    # Reuse the bounded 512 MiB archive cache rather than retaining a second
    # copy of every sector. Public URI/version and exact SHA remain in records.
    destination = archive.download_product(item)
    return {'path': str(destination), 'sha256': digest(destination.read_bytes()), 'product': item}


def initialize(source, root, name='baseline', review_policy='native'):
    global _RUN_NAME, _REVIEW_POLICY
    _RUN_NAME = name
    _REVIEW_POLICY = review_policy
    if hasattr(os, 'nice'):
        os.nice(5)
    os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', NUMEXPR_NUM_THREADS='1',
                      MPLBACKEND='Agg', EXOPLANET_WORLD_WORK_ROOT=str(Path(root) / 'runtime'))
    sys.path.insert(0, str(Path(source) / 'services/worker'))


def download_frozen(root, product, host):
    expected = None
    if 'input_sha256' in host:
        expected = host['input_sha256'].get(product['dataURL'])
        if not expected:
            raise ValueError('Frozen historical input hash unavailable for ' + product['dataURL'])
    item = download(root, product)
    if expected is not None and item['sha256'] != expected:
        raise ValueError('Frozen historical input bytes changed for ' + product['dataURL'])
    return item


def run_host(host, root):
    import csv
    import numpy as np
    from app.discovery import science, reports
    from app.discovery.cadence import write_table
    root = Path(root)
    folder = root / 'working' / _RUN_NAME / host['tic']
    folder.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    options = {**SEARCH, 'reference_sectors': host['selected_sectors'][-1:], 'star': host['star']}
    record = {**host, 'search_options': options, 'state': 'unavailable', 'scores': [], 'review_policy': _REVIEW_POLICY,
              'harness_sha256':digest(Path(__file__).read_bytes())}
    budget = start_budget()
    try:
        if not host['products']:
            raise ValueError('No supported public light curve found for this host.')
        inputs, curves = [], []
        for product in host['products']:
            item = download_frozen(root, product, host)
            inputs.append(item)
            curves.append(science.load_curve(Path(item['path']), item['product'], host['tic']))
        record['inputs'] = inputs
        times = np.concatenate([curve['time'] for curve in curves])
        # Evaluation coverage is frozen before detrending or any detection.
        for truth in host['references']:
            period, epoch, duration = truth.get('pl_orbper'), truth.get('pl_tranmid'), truth.get('pl_trandurh')
            score = {'toi': truth['toi'], 'disposition': truth.get('tfopwg_disp'), 'scorable': bool(period and epoch and duration)}
            if score['scorable']:
                epoch -= 2457000
                cycles = np.rint((times - epoch) / period)
                inside = abs(times - epoch - cycles * period) <= duration / 48
                _, counts = np.unique(cycles[inside], return_counts=True)
                covered = int(np.sum(counts >= 2))
                score.update(covered_events=covered, observable_periodic=covered >= 2,
                             within_declared_search=SEARCH['period_min'] <= period <= SEARCH['period_max'])
            record['scores'].append(score)
        known = {'signals': [], 'checks': [{'source': 'Blind evaluation; labels withheld', 'status': 'checked'}]}
        stage = time.monotonic()
        result = science.search(curves, known, options, lambda *_: None)
        record['search_seconds'] = time.monotonic() - stage
        rows = np.asarray(list(result.pop('csv_data')), dtype=float)
        lanes = result.pop('lane_data', {})
        for lane, payload in lanes.items():
            write_table(folder / f'curve-{host["tic"]}-{lane}.npz', payload['columns'], payload['rows'])
        result.update(tic=host['tic'], star=host['star'], known=known, products=[curve['metadata'] for curve in curves])
        data = np.rec.fromarrays(rows.T, names=result['columns'])
        stage = time.monotonic()
        reports.build_reports(folder, result, render=False, data=data)
        record['vetting_seconds'] = time.monotonic() - stage
        stage = time.monotonic()
        apply_review_policy(result, curves, options, _REVIEW_POLICY)
        record['review_seconds'] = time.monotonic() - stage
        record['covariance_review'] = result.get('covariance_review')
        record.update(state='complete', candidates=result['candidates'], searched_period_days=result['searched_period_days'],
                      initial_coverage=result.get('initial_coverage'), analysis_lanes=result.get('analysis_lanes'),
                      reference_covered_sectors=result.get('reference_covered_sectors'),
                      enhanced_covered_sectors=result.get('enhanced_covered_sectors'), enhanced_cache=result.get('enhanced_cache'))
        record['review_alert_ranks'] = [c['rank'] for c in result['candidates']
                                       if retained_for_review(result, c, _REVIEW_POLICY)]
        for truth, score in zip(host['references'], record['scores']):
            if not score['scorable']:
                continue
            period, epoch, duration = truth['pl_orbper'], truth['pl_tranmid'] - 2457000, truth['pl_trandurh']
            matches, aliases = [], []
            for candidate in result['candidates']:
                phase_error = abs((candidate['epoch_btjd'] - epoch + period / 2) % period - period / 2)
                if phase_error > duration / 24:
                    continue
                if abs(candidate['period_days'] / period - 1) <= .001:
                    matches.append(candidate)
                elif any(abs(candidate['period_days'] / period / factor - 1) <= .001 for factor in (.5, 2)):
                    aliases.append(candidate['rank'])
            score.update(recovered=bool(matches), matched_ranks=[candidate['rank'] for candidate in matches], aliases=aliases,
                flux_clear=any(candidate.get('vetting', {}).get('status') == 'clear' for candidate in matches),
                retained_for_review=any(retained_for_review(result, candidate, _REVIEW_POLICY) for candidate in matches),
                alias_review_ranks=[rank for rank in aliases if rank in record['review_alert_ranks']],
                flux_statuses=[candidate.get('vetting', {}).get('status') for candidate in matches])
    except (Exception, BenchmarkTimeout) as error:
        record.update(state='failed', error=type(error).__name__ + ': ' + str(error))
    finally:
        stop_budget(budget)
        record['seconds'] = time.monotonic() - started
        shutil.rmtree(folder)
    return reports.json_numbers(record)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--source', type=Path, default=ROOT)
    parser.add_argument('--limit', type=int, default=12, help='0 selects the entire requested partition')
    parser.add_argument('--partition', choices=['development', 'tuning', 'sealed-test', 'all'], default='development')
    parser.add_argument('--sectors', type=int, default=1)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--hosts-manifest', type=Path,
                        help='Reuse a prepared host manifest verbatim without refreshing archive products or stellar metadata; requires the frozen toi-roster.json in --root.')
    parser.add_argument('--name', default='baseline', help='Separate outputs for fixed source/coverage experiments')
    parser.add_argument('--review-policy', choices=['native', 'current-survey'], default='native',
                        help='Preserve historical native endpoint, or include deployed covariance review and investigation eligibility. Neither mode performs pixel validation.')
    args = parser.parse_args()
    args.root.mkdir(parents=True, exist_ok=True)
    initialize(args.source, args.root, args.name, args.review_policy)
    if args.hosts_manifest:
        hosts = json.loads(args.hosts_manifest.read_text())
        if not isinstance(hosts, list) or not hosts:
            raise ValueError('Frozen host manifest must be a nonempty list.')
        ids = [host['tic'] for host in hosts]
        if len(set(ids)) != len(ids):
            raise ValueError('Frozen host manifest contains duplicate TICs.')
        if args.partition != 'all' and any(host['partition'] != args.partition for host in hosts):
            raise ValueError('Frozen host manifest does not match the requested partition.')
        if any(len(host['selected_sectors']) > args.sectors for host in hosts):
            raise ValueError('Frozen host manifest exceeds the requested sector limit.')
        # Verify the complete evaluation labels against the frozen roster.
        # Never silently drop a second signal on a selected host.
        grouped = defaultdict(list)
        for row in json.loads((args.root / 'toi-roster.json').read_text()):
            grouped[str(int(row['tid']))].append(row)
        if any(host['references'] != grouped.get(host['tic']) for host in hosts):
            raise ValueError('Frozen host references differ from the frozen TOI roster.')
    else:
        hosts = choose(roster(args.root), args.limit, args.partition)
        hosts = prepare(args.root, hosts, args.sectors)
    if not args.name.replace('-', '').replace('_', '').isalnum():
        parser.error('Use a simple experiment name.')
    scientific_files = {path.name: digest(path.read_bytes()) for path in sorted((args.source / 'services/worker/app/discovery').glob('*.py'))}
    if args.review_policy == 'current-survey':
        base = args.source / 'services/worker/app/discovery'
        for path in sorted((base / 'covariance').glob('*')):
            if path.suffix in {'.py', '.json'}:
                scientific_files[path.relative_to(base).as_posix()] = digest(path.read_bytes())
    descriptor = {'schema': 3, 'source_files': scientific_files, 'search': SEARCH, 'review_policy': args.review_policy,
                  'endpoint': 'Matched-signal investigation eligibility with catalog identities withheld; not final planet classification' if args.review_policy == 'current-survey' else 'Historical native non-concern endpoint',
                  'reference_policy': 'Latest selected sector, matching the automatic survey seed; remaining selected sectors are supplemental.',
                  'harness_sha256': digest(Path(__file__).read_bytes()),
                  'per_target_budget': {'cpu_seconds':900,'wall_seconds':1200},
                  'maximum_sectors': args.sectors, 'partition': args.partition,
                  'hosts_sha256': digest(json.dumps(hosts, sort_keys=True, separators=(',', ':')).encode()),
                  'catalog_sha256': digest((args.root / 'toi-roster.json').read_bytes())}
    settings = args.root / (args.name + '-settings.json')
    if settings.exists() and json.loads(settings.read_text()) != descriptor:
        raise ValueError('This experiment name already has different inputs, source or settings. Choose another name.')
    write(args.root / (args.name + '-hosts.json'), hosts)
    write(settings, descriptor)
    print(f'Prepared {len(hosts)} hosts; {sum(bool(host["products"]) for host in hosts)} have supported products.', flush=True)
    if args.prepare_only:
        return
    output = args.root / (args.name + '.jsonl')
    done = {json.loads(line)['tic'] for line in output.read_text().splitlines()} if output.exists() else set()
    # CPython 3.11 ProcessPoolExecutor(max_tasks_per_child=...) can strand
    # pending futures after recycling all workers. multiprocessing.Pool has a
    # dedicated replacement worker and supports the same bounded lifecycle.
    context = multiprocessing.get_context('spawn')
    remaining = [host for host in hosts if host['tic'] not in done]
    with context.Pool(processes=args.workers, initializer=initialize,
                      initargs=(args.source, args.root, args.name, args.review_policy), maxtasksperchild=8) as pool, output.open('a') as stream:
        for record in pool.imap_unordered(partial(run_host, root=args.root), remaining, chunksize=1):
            stream.write(json.dumps(record, allow_nan=False) + '\n'); stream.flush()
            print(record['tic'], record['state'], round(record['seconds'], 2), flush=True)


if __name__ == '__main__':
    main()
