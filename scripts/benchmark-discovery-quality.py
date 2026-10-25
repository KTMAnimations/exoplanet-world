#!/usr/bin/env python3
"""Fresh, frozen discovery quality/cost benchmark, outside the application queue.

Real public light curves, physically consistent injected planets, structured
noise controls, and separately labelled catalogue signals. All realizations of
a TIC stay in one partition. Labels and injected timing never enter the search.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
import hashlib
import csv
import importlib.util
import io
import json
import math
import multiprocessing
import os
from pathlib import Path
import resource
import shutil
import statistics
import sys
import tarfile
import time

SEED = 'discovery-quality-20261025-fresh-v1'
SEARCH = {'period_min': .5, 'period_max': 15., 'trend_days': 2., 'mask_known': False}
ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('quality_paired', Path(__file__).with_name('benchmark-discovery-paired.py'))
PAIRED = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = PAIRED
spec.loader.exec_module(PAIRED)
WORKER = {}


def digest(value):
    return hashlib.sha256(value).hexdigest()


def save(path, value):
    PAIRED.write(path, value)


def partition(tic):
    n = int(digest((SEED + ':partition:' + tic).encode())[:8], 16) % 10
    return 'development' if n < 6 else 'tuning' if n < 8 else 'sealed-test'


def prepare(args):
    from app.discovery import archive
    if args.output.exists() and not args.resume:
        raise ValueError('Use a new corpus directory; never replace frozen inputs')
    args.output.mkdir(parents=True, exist_ok=args.resume)
    if (args.output / 'manifest.json').exists():
        raise ValueError('The completed manifest is immutable')
    os.environ['EXOPLANET_WORLD_WORK_ROOT'] = str(args.output / 'preparation')
    inventories = {}
    with ThreadPoolExecutor(max_workers=min(5, len(args.sectors))) as pool:
        for sector in args.sectors:
            cached = args.output / f'sector-{sector}-inventory.json'
            if cached.exists():
                inventories[sector] = json.loads(cached.read_text())['products']
        futures = {pool.submit(PAIRED.s3_products, s, args.output): s for s in args.sectors if s not in inventories}
        for future in as_completed(futures):
            sector = futures[future]
            inventories[sector] = future.result()
            print('Inventory', sector, len(inventories[sector]), flush=True)
    selected, seen = [], set()
    for sector in args.sectors:
        rows = sorted(inventories[sector], key=lambda r: digest((SEED + ':select:' + r['tic']).encode()))
        for item in rows:
            if item['tic'] not in seen:
                selected.append(item); seen.add(item['tic'])
                if sum(r['sector'] == sector for r in selected) >= math.ceil(args.hosts / len(args.sectors)):
                    break
    selected = selected[:args.hosts]
    if len(selected) != args.hosts:
        raise ValueError('Incomplete preselected cohort')
    selection = {'seed': SEED, 'items': selected,
        'selection': 'Complete public SPOC inventory per declared sector; TIC hash before looking at flux or labels; unique TIC.'}
    if (args.output / 'selection.json').exists() and json.loads((args.output / 'selection.json').read_text()) != selection:
        raise ValueError('Frozen selection changed')
    save(args.output / 'selection.json', selection)
    try:
        stars = archive.star_details([r['tic'] for r in selected])
    except archive.ArchiveError as error:
        stars = {}
        save(args.output / 'stellar-service-error.json', {'error': str(error),
            'fallback': 'Use recorded FITS catalogue headers; derive mass only when finite logg and radius exist.'})
    inputs = []
    with ThreadPoolExecutor(max_workers=args.download_workers) as pool:
        for item in pool.map(lambda r: PAIRED.download_input(r, args.output), selected):
            star = stars.get(item['tic'], {})
            source = 'Frozen MAST TIC metadata'
            if item['state'] == 'ready' and any(star.get(k) is None for k in ('teff', 'logg', 'radius', 'mass')):
                header = header_star(Path(item['path']))
                star = {**header, **{k: v for k, v in star.items() if v is not None}}
                source = 'Frozen TIC/FITS catalogue values; missing mass derived from logg and radius, with provenance in star'
            item.update(id=item['tic'] + '-' + str(item['sector']), partition=partition(item['tic']),
                        star=star, stellar_source=source)
            inputs.append(item)
            print('Input', len(inputs), '/', len(selected), item['state'], flush=True)
    cases = []
    for item in inputs:
        # Failed acquisition stays in the plan and denominator.
        for index in range(args.injections):
            cases.append({'id': f'{item["id"]}-injection-{index}', 'input_id': item['id'], 'tic': item['tic'],
                'partition': item['partition'], 'kind': 'injection', 'injection_index': index,
                'seed': int(digest(f'{SEED}:{item["tic"]}:injection:{index}'.encode())[:16], 16)})
        for kind in ('native', 'inverted', 'block-permuted'):
            cases.append({'id': item['id'] + '-' + kind, 'input_id': item['id'], 'tic': item['tic'],
                'partition': item['partition'], 'kind': kind,
                'seed': int(digest(f'{SEED}:{item["tic"]}:{kind}'.encode())[:16], 16)})
    manifest = {'schema': 1, 'seed': SEED, 'search': SEARCH, 'inputs': inputs, 'cases': cases,
        'preparer_sha256': digest(Path(__file__).read_bytes()), 'created_at': time.time(),
        'limitations': ['SPOC target selection, not a sky-random population.',
            'Injections precede local detrending, not upstream extraction.',
            'Unmodified stars are unlabelled; noise controls are not field nonplanet probabilities.',
            'Pixel source attribution and planet validation are separate endpoints.']}
    save(args.output / 'manifest.json', manifest)
    print('Frozen', len(inputs), 'hosts', len(cases), 'cases', flush=True)


def header_star(path):
    """Recover catalogue values from the exact FITS input, without assumed stars."""
    from astropy.io import fits
    with fits.open(path) as hdus:
        header = hdus[0].header
        star = {}
        for key, card in [('teff', 'TEFF'), ('logg', 'LOGG'), ('radius', 'RADIUS'), ('mass', 'MASS')]:
            value = header.get(card)
            if isinstance(value, (int, float)) and math.isfinite(value):
                star[key] = float(value)
        if 'mass' not in star and star.get('radius', 0) > 0 and 'logg' in star:
            star['mass'] = 10**star['logg'] / 100 * (star['radius'] * 6.957e8)**2 / (6.67430e-11 * 1.988409870698051e30)
            star['mass_source'] = 'Derived from FITS catalogue logg and radius: M=gR^2/G; not an independent mass measurement'
        star['catalog_header_source_sha256'] = digest(path.read_bytes())
        return star


def prepare_catalog(args):
    """A disjoint labelled-signal cohort, selected before inspecting any flux."""
    if args.output.exists():
        raise ValueError('Use a new catalogue corpus directory')
    args.output.mkdir(parents=True)
    products = {}
    for path in sorted(args.corpus.glob('sector-*-inventory.json')):
        for row in json.loads(path.read_text())['products']:
            if row['tic'] not in products or row['sector'] > products[row['tic']]['sector']:
                products[row['tic']] = row
    excluded = {r['tic'] for r in json.loads((args.corpus / 'manifest.json').read_text())['inputs']}
    by_tic = defaultdict(list)
    toi_bytes, eb_bytes = args.toi_catalog.read_bytes(), args.eb_catalog.read_bytes()
    for row in json.loads(toi_bytes):
        if row.get('tfopwg_disp') not in {'CP', 'KP', 'FP', 'FA'}:
            continue
        p, e, d = row.get('pl_orbper'), row.get('pl_tranmid'), row.get('pl_trandurh')
        if not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in (p, e, d)) or not .5 <= p <= 15:
            continue
        tic = str(int(row['tid']))
        by_tic[tic].append({'name': 'TOI ' + str(row['toi']), 'label': int(row['tfopwg_disp'] in {'CP', 'KP'}),
            'disposition': row['tfopwg_disp'], 'period_days': p, 'epoch_btjd': e - 2457000,
            'duration_hours': d, 'catalog': 'NASA TOI', 'catalog_sha256': digest(toi_bytes)})
    groups = {}
    for kind, label in [('positive', 1), ('false-positive', 0)]:
        groups[kind] = [tic for tic, rows in by_tic.items() if any(r['label'] == label for r in rows)
                        and tic in products and tic not in excluded]
    eb_refs = defaultdict(list)
    for row in csv.DictReader(io.StringIO(eb_bytes.decode('utf-8-sig'))):
        try:
            tic, p, epoch, width = str(int(row['tess_id'])), float(row['period']), float(row['bjd0']), float(row['prim_width_pf'])
        except (ValueError, TypeError):
            continue
        if not all(math.isfinite(v) for v in (p, epoch, width)) or not .5 <= p <= 15 or width <= 0:
            continue
        if tic in products and tic not in excluded and tic not in by_tic:
            eb_refs[tic].append({'name': 'EB ' + tic + ':' + row['signal_id'], 'label': 0, 'disposition': 'EB',
                'period_days': p, 'epoch_btjd': epoch, 'duration_hours': width * p * 24,
                'catalog': 'TESS-EBs, Prsa et al. 2022', 'catalog_sha256': digest(eb_bytes)})
    groups['eb'] = list(eb_refs)
    chosen = []
    for kind, count in [('positive', args.positives), ('false-positive', args.false_positives), ('eb', args.ebs)]:
        ordered = sorted(set(groups[kind]) - excluded, key=lambda tic: digest((SEED + ':catalog:' + kind + ':' + tic).encode()))[:count]
        if len(ordered) != count:
            raise ValueError('Insufficient predeclared catalogue hosts: ' + kind)
        for tic in ordered:
            chosen.append({**products[tic], 'references': (eb_refs if kind == 'eb' else by_tic)[tic], 'cohort': kind})
            excluded.add(tic)
    save(args.output / 'selection.json', {'seed': SEED, 'items': chosen,
        'selection': 'Catalogue-scorable .5–15 day labelled signals, intersected with the same complete SPOC inventories; TIC hash before flux; disjoint cohorts.'})
    inputs, cases = [], []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for item in pool.map(lambda r: PAIRED.download_input(r, args.output), chosen):
            item.update(id=item['tic'] + '-' + str(item['sector']), partition=partition(item['tic']),
                        star=header_star(Path(item['path'])) if item['state'] == 'ready' else {},
                        stellar_source='Frozen FITS catalogue values; mass from catalogue logg and radius when absent')
            inputs.append(item)
            cases.append({'id': item['id'] + '-catalog', 'input_id': item['id'], 'tic': item['tic'],
                'partition': item['partition'], 'kind': 'catalog', 'cohort': item['cohort'],
                'seed': 0, 'references': item['references']})
            print('Catalogue input', len(inputs), '/', len(chosen), item['state'], flush=True)
    save(args.output / 'manifest.json', {'schema': 1, 'seed': SEED, 'search': SEARCH, 'inputs': inputs, 'cases': cases,
        'preparer_sha256': digest(Path(__file__).read_bytes()), 'toi_sha256': digest(toi_bytes), 'eb_sha256': digest(eb_bytes),
        'label_scope': 'Only matched published signals and explicitly reported half/double aliases; unmatched peaks remain unlabelled.',
        'eb_epoch_definition': 'bjd0 is BJD minus 2457000, Prsa et al. Table 1; published primary polychain width is in phase.'})
    for path in (args.toi_catalog, args.eb_catalog):
        shutil.copy2(path, args.output / path.name)


def inject(curve, item, case):
    """Finite-exposure transit on a real curve using its measured stellar density."""
    import batman
    import numpy as np
    from app.discovery.reports import stellar_inputs
    star = stellar_inputs(item['star'])
    if star is None:
        raise ValueError('Cannot construct a density-consistent injection without measured stellar inputs')
    rng = np.random.default_rng(case['seed'])
    period = float(np.exp(rng.uniform(np.log(.65), np.log(15.))))
    # Set planet size independently of stellar radius. A fixed apparent depth
    # on a giant can otherwise inject a stellar-sized object as a "planet".
    planet_radius = [.75, 1.1, 1.6, 2.4, 3.5, 5., 8., 12.5][case['injection_index'] % 8] * float(rng.uniform(.9, 1.1))
    radius = planet_radius * 6.371e6 / (item['star']['radius'] * 6.957e8)
    depth = radius**2 * 1e6
    impact = float(rng.uniform(0, .85))
    # Solar units, days to seconds; no reference catalogue period enters here.
    axis = (6.67430e-11 * item['star']['mass'] * 1.988409870698051e30 * (period * 86400)**2 /
            (4 * math.pi**2))**(1 / 3) / (item['star']['radius'] * 6.957e8)
    if axis <= 1 + radius:
        raise ValueError('Injected orbit intersects the measured star; explicit invalid geometry')
    inc = math.acos(impact / axis)
    duration = period / math.pi * math.asin(math.sqrt((1 + radius)**2 - impact**2) / (axis * math.sin(inc)))
    epoch = float(curve['time'].min() + rng.uniform(0, period))
    params = batman.TransitParams()
    params.t0, params.per, params.rp, params.a = epoch, period, radius, axis
    params.inc, params.ecc, params.w = math.degrees(inc), 0., 90.
    params.u, params.limb_dark = [star['u1'], star['u2']], 'quadratic'
    exposure = float(np.median(np.diff(curve['time'])))
    model = batman.TransitModel(params, curve['time'], supersample_factor=7, exp_time=exposure).light_curve(params)
    truth = {'period_days': period, 'epoch_btjd': epoch, 'duration_hours': duration * 24,
        'nominal_depth_ppm': depth, 'radius_ratio': radius, 'impact_parameter': impact, 'a_over_rstar': axis,
        'planet_radius_earth': planet_radius, 'injection_geometry_version': 2,
        'limb_darkening': params.u, 'supersamples': 7, 'exposure_days': exposure, 'stellar_density_consistent': True}
    return {**curve, 'raw': curve['raw'] * model, 'flux': curve['flux'] * model}, truth


def initialize(source, output, manifest):
    os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1',
        NUMEXPR_NUM_THREADS='1', MPLBACKEND='Agg', EXOPLANET_WORLD_WORK_ROOT=str(Path(output) / 'runtime'))
    sys.path.insert(0, str(Path(source) / 'services/worker'))
    from app.discovery import science
    WORKER.update(science=science, output=Path(output), inputs={i['id']: i for i in manifest['inputs']},
                  search=manifest['search'], startup_cpu_seconds=time.process_time())


def review(candidate):
    """Operational review endpoint, with clean flux passes separately reported."""
    v = candidate.get('vetting', {})
    return v.get('status') != 'concern'


def run_case(case):
    import numpy as np
    from unittest.mock import patch
    from app.discovery import reports, legacy_search
    from app.discovery.cadence import write_table
    science = WORKER['science']; item = WORKER['inputs'][case['input_id']]
    started, cpu = time.monotonic(), time.process_time()
    stages, cpu_stages = {}, {}
    folder = WORKER['output'] / 'working' / case['id']
    record = {k: case[k] for k in ('id', 'tic', 'input_id', 'partition', 'kind', 'seed')}
    if 'cohort' in case:
        record['cohort'] = case['cohort']
    def measured(name, fn):
        def invoke(*args, **kwargs):
            wall, clock = time.monotonic(), time.process_time()
            try:
                return fn(*args, **kwargs)
            finally:
                stages[name] = stages.get(name, 0) + time.monotonic() - wall
                cpu_stages[name] = cpu_stages.get(name, 0) + time.process_time() - clock
        return invoke
    try:
        if item['state'] != 'ready':
            raise ValueError('Frozen archive input unavailable: ' + item.get('reason', 'unknown'))
        if digest(Path(item['path']).read_bytes()) != item['sha256']:
            raise ValueError('Frozen input hash changed')
        curve = measured('load', science.load_curve)(Path(item['path']), item['product'], case['tic'])
        coverage = curve['time'].copy()
        record.update(input_sha256=item['sha256'], coverage_sha256=digest(coverage.astype('<f8').tobytes()),
                      input_cadences=len(coverage))
        truth = None
        if case['kind'] == 'injection':
            curve, truth = measured('injection', inject)(curve, item, case)
        elif case['kind'] == 'inverted':
            curve = {**curve, 'flux': 2 - curve['flux'], 'raw': 2 - curve['raw']}
        elif case['kind'] == 'block-permuted':
            blocks = np.floor((coverage - coverage.min()) / .5).astype(int)
            groups = [np.flatnonzero(blocks == b) for b in np.unique(blocks)]
            rng = np.random.default_rng(case['seed'])
            order = np.concatenate([groups[i] for i in rng.permutation(len(groups))])
            curve = {**curve, **{key: curve[key][order] for key in ('flux', 'raw', 'error')}}
        truths = [truth] if truth else case.get('references', [])
        record['truths'] = truths
        probes = [PAIRED.grade_signal({'period_days': t['period_days'], 'epoch_btjd': t['epoch_btjd']}, t, coverage) for t in truths]
        record['coverage'] = probes
        known = {'signals': [], 'checks': [{'source': 'Frozen blind benchmark', 'status': 'checked'}]}
        options = {**WORKER['search'], 'star': item['star']}
        with ExitStack() as stack:
            stack.enter_context(patch.object(science, 'detrend', measured('detrend', science.detrend)))
            stack.enter_context(patch.object(legacy_search, 'detrend', measured('detrend', legacy_search.detrend)))
            stack.enter_context(patch.object(science.BoxLeastSquares, 'power', measured('bls', science.BoxLeastSquares.power)))
            result = measured('search', science.search)([curve], known, options, lambda *_: None)
        rows = np.asarray(list(result.pop('csv_data')), dtype=float)
        folder.mkdir(parents=True)
        for lane, payload in result.pop('lane_data', {}).items():
            write_table(folder / f'curve-{case["tic"]}-{lane}.npz', payload['columns'], payload['rows'])
        result.update(tic=case['tic'], star=item['star'], known=known, products=[curve['metadata']],
                      stellar_source=item.get('stellar_source', 'Frozen MAST TIC'))
        measured('vetting', reports.build_reports)(folder, result, render=False,
            data=np.rec.fromarrays(rows.T, names=result['columns']))
        candidates = result['candidates']
        try:
            from app.discovery.timing_refinement import selected_candidates
            reviewed = selected_candidates(candidates)
        except ModuleNotFoundError as error:
            if error.name != 'app.discovery.timing_refinement':
                raise
            reviewed = candidates
        scores = []
        for t, probe in zip(truths, probes):
            grades = [PAIRED.grade_signal(c, t, coverage) for c in candidates]
            matched = [c for c, g in zip(candidates, grades) if g['strict_detection']]
            alias = [c for c, g in zip(candidates, grades) if g['alias']]
            review_grades = [PAIRED.grade_signal(c, t, coverage) for c in reviewed]
            review_matched = [c for c, g in zip(reviewed, review_grades) if g['strict_detection']]
            review_alias = [c for c, g in zip(reviewed, review_grades) if g['alias']]
            scores.append({'truth': t, **probe, 'detected': bool(matched),
                'review_alert': any(review(c) for c in review_matched),
                'flux_clear': any(c['vetting']['status'] == 'clear' for c in review_matched),
                'matched_ranks': [c['rank'] for c in matched], 'alias_ranks': [c['rank'] for c in alias],
                'review_matched_ranks': [c['rank'] for c in review_matched],
                'alias_review_alert': any(review(c) for c in review_alias)})
        record.update(state='complete', candidates=candidates, scores=scores,
                      trial_periods=result.get('trial_periods'), analysis_lanes=result.get('analysis_lanes'),
                      source_attribution='not_evaluated', planet_validation='not_evaluated')
    except Exception as error:
        record.update(state='failed', error=type(error).__name__ + ': ' + str(error))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    record.update(cpu_seconds=time.process_time() - cpu, wall_seconds=time.monotonic() - started,
        cpu_stages=cpu_stages, wall_stages=stages, startup_cpu_seconds=WORKER.pop('startup_cpu_seconds', 0.),
        peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == 'darwin' else 1024))
    return reports.json_numbers(record)


def run(args):
    manifest = json.loads(args.manifest.read_text())
    cases = [c for c in manifest['cases'] if args.partition == 'all' or c['partition'] == args.partition]
    cases.sort(key=lambda c: digest((SEED + ':order:' + c['id']).encode()))
    if args.limit:
        cases = cases[:args.limit]
    if args.output.exists():
        raise ValueError('Choose a new run directory')
    args.output.mkdir(parents=True)
    source = args.source.resolve()
    hashes = PAIRED.source_hashes(source)
    plan = {'schema': 1, 'manifest_sha256': digest(args.manifest.read_bytes()),
        'harness_sha256': digest(Path(__file__).read_bytes()), 'scorer_sha256': digest(Path(PAIRED.__file__).read_bytes()),
        'source_sha256': hashes, 'source': str(source), 'workers': args.workers, 'partition': args.partition,
        'cases': cases, 'load_average_start': os.getloadavg()}
    save(args.output / 'plan.json', plan)
    print('Planned', len(cases), 'cases', flush=True)
    started = time.monotonic()
    records = []
    with multiprocessing.get_context('spawn').Pool(processes=args.workers, initializer=initialize,
            initargs=(str(source), str(args.output.resolve()), manifest), maxtasksperchild=100) as pool:
        for record in pool.imap_unordered(run_case, cases, chunksize=1):
            records.append(record)
            save(args.output / 'cases' / (record['id'] + '.json'), record)
            if len(records) % 5 == 0 or len(records) == len(cases):
                print(len(records), '/', len(cases), round(time.monotonic() - started, 1), 's', record['state'], flush=True)
    if PAIRED.source_hashes(source) != hashes:
        raise ValueError('Scientific source changed during run')
    elapsed = time.monotonic() - started
    summary = {**plan, 'cases': records, 'elapsed_seconds': elapsed,
        'cpu_seconds': sum(r['cpu_seconds'] for r in records),
        'process_cpu_seconds': sum(r['cpu_seconds'] + r['startup_cpu_seconds'] for r in records),
        'load_average_end': os.getloadavg(), 'cases_per_hour': len(records) / elapsed * 3600,
        'median_case_wall_seconds': statistics.median(r['wall_seconds'] for r in records) if records else None}
    save(args.output / 'report.json', summary)


def summarize(records):
    """Keep generation, search, review and complete flux screening distinct."""
    from collections import Counter
    output = {'cases': len(records), 'states': dict(Counter(r['state'] for r in records)),
        'injection_generation_unavailable': sum(r['kind'] == 'injection' and not r.get('truths') for r in records),
        'cpu_seconds': sum(r['cpu_seconds'] for r in records), 'groups': {}}
    for row in records:
        truths, probes = row.get('truths', []), row.get('coverage', [])
        measured = row.get('scores', [])
        for index, (truth, probe) in enumerate(zip(truths, probes)):
            key = 'injected-transit' if row['kind'] == 'injection' else 'catalogue-positive' if truth['label'] else 'catalogue-negative'
            group = output['groups'].setdefault(key, dict(planned=0, eligible=0, detected=0, review_retained=0, flux_clear=0,
                alias_inclusive_detected=0, alias_inclusive_review_retained=0, failed_search=0))
            group['planned'] += 1
            if not probe['common_search_scope']:
                continue
            group['eligible'] += 1
            score = measured[index] if index < len(measured) else {}
            group['detected'] += int(bool(score.get('detected')))
            group['review_retained'] += int(bool(score.get('review_alert')))
            group['flux_clear'] += int(bool(score.get('flux_clear')))
            group['alias_inclusive_detected'] += int(bool(score.get('detected') or score.get('alias_ranks')))
            group['alias_inclusive_review_retained'] += int(bool(score.get('review_alert') or score.get('alias_review_alert')))
            group['failed_search'] += row['state'] != 'complete'
    for kind in ('native', 'inverted', 'block-permuted'):
        rows = [r for r in records if r['kind'] == kind]
        output['groups'][kind] = {'curves': len(rows), 'hosts': len({r['tic'] for r in rows}),
            'review_retained_hosts': sum(any(review(c) for c in r.get('candidates', [])) for r in rows),
            'flux_clear_hosts': sum(any(c.get('vetting', {}).get('status') == 'clear' for c in r.get('candidates', [])) for r in rows),
            'interpretation': 'Unknown native signals, no negative label' if kind == 'native' else 'Structured-control trigger rate, not field false-positive probability'}
    return output


def numerical(value):
    if isinstance(value, dict):
        return {k: numerical(v) for k, v in value.items() if k != 'ses_mes_execution'}
    if isinstance(value, list):
        return [numerical(v) for v in value]
    return value


def compare(args):
    before, after = [json.loads((p / 'report.json').read_text()) for p in (args.baseline, args.experiment)]
    for key in ('manifest_sha256', 'harness_sha256', 'scorer_sha256', 'workers', 'partition'):
        if before[key] != after[key]:
            raise ValueError('Paired experiment mismatch: ' + key)
    a, b = [{r['id']: r for r in arm['cases']} for arm in (before, after)]
    if a.keys() != b.keys():
        raise ValueError('Paired case set changed')
    mismatch, original_mismatch, eligibility, gains, losses, host_changes = [], [], [], [], [], {}
    for key, row in a.items():
        other = b[key]
        if (row.get('input_sha256'), row.get('coverage_sha256')) != (other.get('input_sha256'), other.get('coverage_sha256')):
            raise ValueError('Paired input bytes changed: ' + key)
        if row.get('coverage') != other.get('coverage'):
            eligibility.append(key)
        if numerical(row.get('candidates')) != numerical(other.get('candidates')):
            mismatch.append(key)
        by_rank = {c['rank']: c for c in other.get('candidates', [])}
        if any(numerical(c) != numerical(by_rank.get(c['rank'])) for c in row.get('candidates', [])):
            original_mismatch.append(key)
        for old, new in zip(row.get('scores', []), other.get('scores', [])):
            if not old['common_search_scope']:
                continue
            if old['detected'] and not new['detected']:
                losses.append(key)
            if new['detected'] and not old['detected']:
                gains.append(key)
            if row['kind'] == 'injection' or old['truth'].get('label') == 1:
                delta = host_changes.setdefault(row['tic'], [0, 0])
                delta[0] += int(new['review_alert']) - int(old['review_alert']); delta[1] += 1
    result = {'baseline': summarize(list(a.values())), 'experiment': summarize(list(b.values())),
        'paired_cases': len(a), 'candidate_or_metric_mismatches': mismatch, 'eligibility_mismatches': eligibility,
        'original_candidate_or_metric_mismatches': original_mismatch,
        'strict_detection_gains': gains, 'strict_detection_losses': losses,
        'positive_review_delta_host_cluster_95pct': PAIRED.cluster_interval(host_changes),
        'cpu_speedup': before['cpu_seconds'] / after['cpu_seconds'],
        'process_cpu_speedup': before['process_cpu_seconds'] / after['process_cpu_seconds'],
        'wall_speedup': before['elapsed_seconds'] / after['elapsed_seconds'],
        'timing_scope': 'Offline cached-input search and numerical vetting. Concurrent host load, startup and compiler effects must be considered; not live survey throughput.'}
    save(args.output, result)
    print(json.dumps({k: v for k, v in result.items() if k not in {'baseline', 'experiment'}}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    p = commands.add_parser('prepare')
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--hosts', type=int, default=60)
    p.add_argument('--injections', type=int, default=8)
    p.add_argument('--sectors', type=int, nargs='+', default=[1, 9, 37, 61, 98])
    p.add_argument('--download-workers', type=int, default=4)
    p.add_argument('--resume', action='store_true', help='Resume acquisition using the identical recorded selection')
    p = commands.add_parser('prepare-catalog')
    p.add_argument('--corpus', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--toi-catalog', type=Path, required=True)
    p.add_argument('--eb-catalog', type=Path, required=True)
    p.add_argument('--positives', type=int, default=32)
    p.add_argument('--false-positives', type=int, default=24)
    p.add_argument('--ebs', type=int, default=24)
    p = commands.add_parser('run')
    p.add_argument('--manifest', type=Path, required=True)
    p.add_argument('--source', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--workers', type=int, default=4)
    p.add_argument('--partition', choices=['development', 'tuning', 'sealed-test', 'all'], default='development')
    p.add_argument('--limit', type=int)
    p = commands.add_parser('compare')
    p.add_argument('--baseline', type=Path, required=True)
    p.add_argument('--experiment', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'prepare':
        if not 5 <= args.hosts <= 1000 or not 1 <= args.injections <= 16 or not 1 <= args.download_workers <= 8:
            parser.error('Use 5–1000 hosts, 1–16 injections and 1–8 downloads')
        sys.path.insert(0, str(ROOT / 'services/worker'))
        prepare(args)
    elif args.command == 'prepare-catalog':
        if any(not 1 <= n <= 1000 for n in (args.positives, args.false_positives, args.ebs)):
            parser.error('Use 1–1000 hosts in each catalogue stratum')
        prepare_catalog(args)
    elif args.command == 'compare':
        compare(args)
    else:
        if not 1 <= args.workers <= 8 or (args.limit is not None and args.limit < 1):
            parser.error('Use 1–8 workers and a positive optional limit')
        run(args)


if __name__ == '__main__':
    main()
