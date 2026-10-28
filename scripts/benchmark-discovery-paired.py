#!/usr/bin/env python3
"""Frozen-input, offline paired discovery experiments; never uses the live queue.

prepare: preselect real public SPOC hosts and deterministic injected/null cases.
run: execute one immutable source snapshot with a persistent bounded worker pool.
compare: paired results with explicit gains/losses and scoped speed measurements.

Other pipelines can use the same manifest schema with their real FITS products.
No field false-positive probability or new planet is inferred from this harness.
"""
from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from collections import Counter
import hashlib
import importlib.metadata
import json
import math
import multiprocessing
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import sys
import time
import xml.etree.ElementTree as ET

VERSION = 2
SEED = 'exorelay-paired-20261022-v1'
BASE_URL = 'https://stpubdata.s3.amazonaws.com/'
SEARCH = {'period_min': .5, 'period_max': 15., 'trend_days': 2., 'mask_known': False}
LIMITATIONS = [
    'Default corpus is SPOC 120-second data across five sectors, not all TESS pipelines/cadences.',
    'Flux injections precede local detrending; they do not measure upstream extraction losses or source attribution.',
    'Unmodified real light curves have unknown labels and never count as false positives.',
    'Inversion and block permutation retain only some real noise properties.',
    'Search-only throughput excludes archive requests, source vetting, rendering and follow-up.',
    'Selected known reference hosts are regression data; their split is never fresh validation.',
]


def sha(value):
    return hashlib.sha256(value).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temp.replace(path)


def source_hashes(source):
    return {str(p.relative_to(source)): sha(p.read_bytes())
            for p in sorted((source / 'services/worker/app/discovery').rglob('*'))
            if p.is_file() and p.suffix in {'.py', '.json'}}


def host_partition(tic):
    n = int(sha((SEED + ':partition:' + tic).encode())[:8], 16) % 10
    return 'development' if n < 6 else 'tuning' if n < 8 else 'sealed-test'


def s3_products(sector, destination):
    import requests
    session = requests.Session()
    token, products, pages = None, [], []
    for page in range(150):
        query = {'list-type': '2', 'prefix': f'tess/public/tid/s{sector:04d}/', 'max-keys': 1000}
        if token:
            query['continuation-token'] = token
        response = session.get(BASE_URL, params=query, timeout=(8, 45))
        response.raise_for_status()
        root = ET.fromstring(response.content)
        ns = {'s': 'http://s3.amazonaws.com/doc/2006-03-01/'}
        pages.append({'url': response.url, 'sha256': sha(response.content)})
        for entry in root.findall('s:Contents', ns):
            key = entry.findtext('s:Key', namespaces=ns)
            match = re.search(r'-s(\d{4})-(\d{16})-\d{4}-s_lc\.fits$', key or '')
            if not match:
                continue
            tic = str(int(match.group(2)))
            products.append({'tic': tic, 'sector': sector, 'download_url': BASE_URL + key,
                'bytes': int(entry.findtext('s:Size', namespaces=ns)),
                'product': {'dataURL': 'mast:TESS/product/' + key.rsplit('/', 1)[-1],
                    'sequence_number': sector, 'provenance_name': 'SPOC', 'obsid': key,
                    'target_name': tic}})
        if root.findtext('s:IsTruncated', namespaces=ns) != 'true':
            write(destination / f'sector-{sector}-inventory.json', {'pages': pages, 'products': products})
            return products
        token = root.findtext('s:NextContinuationToken', namespaces=ns)
    raise ValueError('Public manifest exceeds bounded page count; selection not completed')


def download_input(item, root):
    import requests
    path = root / 'fits' / (item['tic'] + '-' + str(item['sector']) + '.fits')
    path.parent.mkdir(exist_ok=True)
    if path.exists():
        data = path.read_bytes()
    else:
        last = None
        for _ in range(3):
            try:
                response = requests.get(item['download_url'], timeout=(8, 45))
                response.raise_for_status()
                data = response.content
                if len(data) > 32 * 1024**2 or not data.startswith(b'SIMPLE'):
                    raise ValueError('Unexpected archive product')
                path.write_bytes(data)
                break
            except (requests.RequestException, ValueError) as error:
                last = error
        else:
            return {**item, 'state': 'unavailable', 'reason': str(last)}
    if item.get('sha256') and sha(data) != item['sha256']:
        raise ValueError('Pinned FITS hash changed')
    return {**item, 'path': str(path.resolve()), 'sha256': sha(data), 'state': 'ready'}


def case_plan(inputs, injections=8):
    """Fix randomization before detection; all realizations of a host stay together."""
    cases = []
    for item in inputs:
        if item['state'] != 'ready':
            continue
        tic = item['tic']
        for index in range(injections):
            seed = int(sha(f'{SEED}:{tic}:{index}'.encode())[:16], 16)
            cases.append({'id': f'{tic}-{item["sector"]}-inject-{index}', 'tic': tic,
                'input_id': item['id'], 'partition': item['partition'], 'kind': 'injection',
                'injection_index': index, 'seed': seed})
        for kind in ('native', 'inverted', 'block-permuted'):
            cases.append({'id': f'{tic}-{item["sector"]}-{kind}', 'tic': tic,
                'input_id': item['id'], 'partition': item['partition'], 'kind': kind,
                'seed': int(sha(f'{SEED}:{tic}:{kind}'.encode())[:16], 16)})
    return cases


def prepare(args):
    if args.output.exists():
        raise ValueError('Use a new corpus directory; original selection is immutable')
    args.output.mkdir(parents=True)
    all_selected, seen = [], set()
    for sector in args.sectors:
        products = s3_products(sector, args.output)
        products = sorted(products, key=lambda p: sha((SEED + ':select:' + p['tic']).encode()))
        per_sector = math.ceil(args.hosts / len(args.sectors))
        chosen = []
        for product in products:
            if product['tic'] not in seen:
                chosen.append(product)
                seen.add(product['tic'])
            if len(chosen) >= per_sector:
                break
        all_selected.extend(chosen)
        print('Manifest', sector, len(products), 'products;', len(chosen), 'selected', flush=True)
    selected = all_selected[:args.hosts]
    if len(selected) != args.hosts:
        raise ValueError('Could not preselect the requested independent hosts')
    write(args.output / 'selection.json', {'seed': SEED, 'items': selected,
        'selection': 'Hash order within sector; unique TIC across sectors; no flux/label inspection'})
    inputs = []
    with ThreadPoolExecutor(max_workers=args.download_workers) as pool:
        futures = [pool.submit(download_input, item, args.output) for item in selected]
        for future in as_completed(futures):
            item = future.result()
            item.update(id=item['tic'] + '-' + str(item['sector']), partition=host_partition(item['tic']))
            inputs.append(item)
            if len(inputs) % 25 == 0:
                print('Downloaded', len(inputs), 'of', len(selected), flush=True)
    inputs.sort(key=lambda item: item['id'])
    result = {'version': VERSION, 'seed': SEED, 'created_at_unix': time.time(), 'search': SEARCH,
        'scorer_sha256': sha(Path(__file__).read_bytes()), 'limitations': LIMITATIONS,
        'inputs': inputs, 'cases': case_plan(inputs, args.injections),
        'states': dict(Counter(i['state'] for i in inputs))}
    write(args.output / 'manifest.json', result)
    print('Frozen corpus', args.output / 'manifest.json', result['states'], len(result['cases']), 'cases', flush=True)


def fetch(args):
    """Rehydrate pinned public inputs; never silently accept reprocessed bytes."""
    if args.output.exists():
        raise ValueError('Use a new input directory')
    args.output.mkdir(parents=True)
    manifest = json.loads(args.manifest.read_text())
    inputs = []
    with ThreadPoolExecutor(max_workers=args.download_workers) as pool:
        futures = [pool.submit(download_input, item, args.output) for item in manifest['inputs']]
        for future in as_completed(futures):
            item = future.result()
            if item['state'] != 'ready':
                raise ValueError('Pinned input unavailable: ' + item['tic'])
            inputs.append(item)
    manifest.update(inputs=sorted(inputs, key=lambda i: i['id']),
                    original_manifest_sha256=sha(args.manifest.read_bytes()))
    write(args.output / 'manifest.json', manifest)


_WORKER = {}


def initialize_worker(source, output, manifest, vet, review_mode='matched'):
    work_root = str(Path(output) / 'work')
    os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1',
        NUMEXPR_NUM_THREADS='1', MPLBACKEND='Agg', EXORELAY_WORK_ROOT=work_root,
        EXOPLANET_WORLD_WORK_ROOT=work_root)
    sys.path.insert(0, str(Path(source) / 'services/worker'))
    _WORKER['review_mode'] = review_mode
    from app.discovery import science
    legacy = None
    if (Path(source) / 'services/worker/app/discovery/legacy_search.py').exists():
        from app.discovery import legacy_search as legacy
    import numpy as np
    _WORKER.update(science=science, np=np, inputs={i['id']: i for i in manifest['inputs']},
        search=manifest['search'], output=Path(output), vet=vet,
        startup_cpu_seconds=time.process_time(), legacy_search=legacy)


def injected_curve(curve, case):
    """Physical finite-exposure transit injection on real corrected/raw flux."""
    import numpy as np
    import batman
    rng = np.random.default_rng(case['seed'])
    t = curve['time']
    period = float(np.exp(rng.uniform(np.log(.65), np.log(15.))))
    duration_hours = float(np.exp(rng.uniform(np.log(.5), np.log(min(7., period * 24 * .12)))))
    depths = [100, 200, 400, 800, 1600, 3200, 6400, 12800]
    depth_ppm = depths[case['injection_index'] % len(depths)] * float(rng.uniform(.8, 1.2))
    radius = math.sqrt(depth_ppm / 1e6)
    impact = float(rng.uniform(0, .85))
    duration = duration_hours / 24
    axis = math.sqrt(impact**2 + ((1 + radius)**2 - impact**2) /
                     math.sin(math.pi * duration / period)**2)
    epoch = float(t.min() + rng.uniform(0, period))
    params = batman.TransitParams()
    params.t0, params.per, params.rp, params.a = epoch, period, radius, axis
    params.inc, params.ecc, params.w = math.degrees(math.acos(impact / axis)), 0., 90.
    params.u, params.limb_dark = [.3, .2], 'quadratic'
    exposure = float(np.median(np.diff(t)))
    model = batman.TransitModel(params, t, supersample_factor=7, exp_time=exposure).light_curve(params)
    output = {**curve, 'raw': curve['raw'] * model, 'flux': curve['flux'] * model}
    return output, {'period_days': period, 'epoch_btjd': epoch, 'duration_hours': duration_hours,
        'nominal_depth_ppm': depth_ppm, 'radius_ratio': radius, 'impact_parameter': impact,
        'a_over_rstar': axis, 'injection_geometry_version': 2,
        'limb_darkening': [.3,.2], 'supersamples': 7, 'exposure_days': exposure}


def grade_signal(candidate, truth, times):
    import numpy as np
    period = truth['period_days']
    error = abs(candidate['period_days'] / period - 1)
    epoch = candidate.get('epoch_btjd', candidate.get('epoch_bjd_tdb', 2457000) - 2457000)
    offset = abs((epoch - truth['epoch_btjd'] + period / 2) % period - period / 2)
    duration = truth['duration_hours'] / 24
    phase_ok = offset <= duration
    aliases = [h for h in (.5, 2.) if abs(candidate['period_days'] / period / h - 1) <= .001]
    true_cycles = np.rint((times - truth['epoch_btjd']) / period)
    true_inside = np.abs(times - truth['epoch_btjd'] - true_cycles * period) < duration / 2
    _, counts = np.unique(true_cycles[true_inside], return_counts=True)
    covered = int(np.sum(counts >= 2))
    return {'strict_detection': bool(error <= .001 and phase_ok), 'period_relative_error': error,
        'epoch_offset_hours': offset * 24, 'alias': aliases[0] if aliases and phase_ok else None,
        'covered_events': covered, 'common_search_scope': .5 <= period <= 15 and covered >= 2}


def reference_label(reference, references):
    """Do not promote stale TOI CP aliases into an extra canonical planet."""
    if (reference.get('label') == 'confirmed' and reference.get('source') == 'NASA TOI'
            and any(r.get('source') == 'NASA pscomppars' for r in references)):
        return 'catalog-conflict'
    return reference['label']


def reference_truth(reference):
    """Accept both archived normalized references and NASA table rows explicitly."""
    if all(key in reference for key in ('period_days', 'epoch_btjd', 'duration_hours')):
        truth = {key: reference[key] for key in ('period_days', 'epoch_btjd', 'duration_hours')}
    else:
        truth = {'period_days': reference['pl_orbper'], 'epoch_btjd': reference['pl_tranmid'] - 2457000,
                 'duration_hours': reference['pl_trandur']}
    if any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in truth.values()):
        raise ValueError('Reference timing must be finite and explicitly normalized.')
    if not 0 < truth['duration_hours'] / 24 < truth['period_days']:
        raise ValueError('Reference has invalid period or transit duration.')
    return truth


def review_alert(candidate):
    decision = (candidate.get('covariance_review') or {}).get('alert')
    return decision if isinstance(decision, bool) else (candidate.get('vetting') or {}).get('status') == 'clear'


def retained_status(candidates, require_review=False):
    """Incomplete numerical vetting never counts as successful retention."""
    selected = [c for c in candidates if not require_review or review_alert(c)]
    statuses = [(c.get('vetting') or {}).get('status') for c in selected]
    if 'clear' in statuses:
        return True
    return None if any(s != 'concern' for s in statuses) else False


def run_case(case):
    import resource
    from contextlib import ExitStack
    import numpy as np
    from unittest.mock import patch
    science = _WORKER['science']
    item = _WORKER['inputs'][case['input_id']]
    started, cpu = time.perf_counter(), time.process_time()
    stages = {}
    def timed(name, function):
        def invoke(*args, **kwargs):
            t = time.perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                stages[name] = stages.get(name, 0) + time.perf_counter() - t
        return invoke
    record = {k: case[k] for k in ('id', 'tic', 'input_id', 'partition', 'kind', 'seed')}
    try:
        if item.get('state', 'ready') != 'ready':
            raise ValueError('Frozen archive input unavailable: ' + item.get('error', item.get('reason', 'unknown')))
        if sha(Path(item['path']).read_bytes()) != item['sha256']:
            raise ValueError('Frozen input hash mismatch')
        curve = timed('load', science.load_curve)(Path(item['path']), item['product'], case['tic'])
        coverage = curve['time'].copy()
        record.update(input_sha256=item['sha256'], coverage_times_sha256=sha(coverage.astype('<f8').tobytes()),
            input_cadences=len(coverage), pipeline=item['product']['provenance_name'],
            cadence_seconds=curve['metadata']['cadence_seconds'])
        truth = None
        if case['kind'] == 'injection':
            curve, truth = timed('injection', injected_curve)(curve, case)
        elif case['kind'] == 'inverted':
            curve = {**curve, 'flux': 2 - curve['flux'], 'raw': 2 - curve['raw']}
        elif case['kind'] == 'block-permuted':
            rng = np.random.default_rng(case['seed'])
            blocks = np.floor((coverage - coverage.min()) / .5).astype(int)
            groups = [np.flatnonzero(blocks == block) for block in np.unique(blocks)]
            order = np.concatenate([groups[i] for i in rng.permutation(len(groups))])
            curve = {**curve, **{k:curve[k][order] for k in ('flux','raw','error')}}
        if truth:
            # Fix eligibility before the algorithm runs, including if it fails.
            probe = grade_signal({'period_days': truth['period_days'], 'epoch_btjd': truth['epoch_btjd']}, truth, coverage)
            record.update(truth=truth, common_search_scope=probe['common_search_scope'],
                          covered_events=probe['covered_events'])
        known = {'signals': [], 'checks': [{'source': 'LOCAL BLIND TEST ONLY', 'status': 'checked'}],
            'exofop_url': f'https://exofop.ipac.caltech.edu/tess/target.php?id={case["tic"]}'}
        with ExitStack() as stack:
            stack.enter_context(patch.object(science, 'detrend', timed('detrend', science.detrend)))
            if _WORKER.get('legacy_search') is not None:
                legacy = _WORKER['legacy_search']
                stack.enter_context(patch.object(legacy, 'detrend', timed('detrend', legacy.detrend)))
            stack.enter_context(patch.object(science.BoxLeastSquares, 'power', timed('bls', science.BoxLeastSquares.power)))
            result = timed('search', science.search)([curve], known, _WORKER['search'], lambda *a:None)
        rows = result.pop('csv_data', None)
        lane_data = result.pop('lane_data', {})
        candidates = result['candidates']
        grades = [grade_signal(c, truth, coverage) for c in candidates] if truth else []
        matched = [c['rank'] for c,g in zip(candidates,grades) if g['strict_detection']]
        record['initial_strict_detection'] = bool(matched)
        if _WORKER['vet'] and (_WORKER.get('review_mode') in {'all', 'whole'} or matched or case['kind'] != 'injection'):
            import csv
            from app.discovery import reports
            folder = _WORKER['output'] / 'evidence' / case['id']
            folder.mkdir(parents=True)
            data = np.asarray(list(rows))
            with (folder / f'curve-{case["tic"]}.csv').open('w') as stream:
                writer=csv.writer(stream);writer.writerow(result['columns']);writer.writerows(data)
            if lane_data:
                from app.discovery.cadence import write_table
                for lane, payload in lane_data.items():
                    write_table(folder / f'curve-{case["tic"]}-{lane}.npz', payload['columns'], payload['rows'])
            result.update(tic=case['tic'], star=item.get('star',{}),
                stellar_source=item.get('star', {}).get('source', 'Frozen benchmark metadata'),
                known=known, products=[curve['metadata']])
            import inspect
            kwargs = {'render': False, 'data': np.rec.fromarrays(data.T, names=result['columns'])} if 'render' in inspect.signature(reports.build_reports).parameters else {}
            timed('vetting', reports.build_reports)(folder, result, **kwargs)
            if _WORKER.get('review_mode') == 'whole':
                from app.discovery.covariance.pipeline import apply as apply_review
                timed('covariance_review', apply_review)(result, [curve], {**_WORKER['search'], 'survey': True, 'shared': True})
                for candidate in result['candidates']:
                    if candidate.get('covariance_review', {}).get('origin') == 'covariance':
                        timed('proposal_vetting', reports.vet_covariance_hypothesis)(folder, result, candidate)
            candidates = result['candidates']
        # Complete numerical vetting can append fitted timing hypotheses. Grade
        # those independently rather than reusing pre-fit rank matches.
        grades = [grade_signal(c, truth, coverage) for c in candidates] if truth else []
        matched = [c['rank'] for c,g in zip(candidates,grades) if g['strict_detection']]
        record.update(state='complete', truth=truth, searched_period_days=result['searched_period_days'],
            candidates=[{k:c.get(k) for k in ('rank','period_days','epoch_btjd','duration_hours','snr','transits','depth_ppm','vetting','analysis_lane','timing_refinement','covariance_review')} for c in candidates],
            grades=grades, strict_detection=bool(matched),
            retained=retained_status([c for c in candidates if c['rank'] in matched], _WORKER.get('review_mode')=='whole') if _WORKER['vet'] else None,
            review_retained=any(review_alert(c) for c in candidates if c['rank'] in matched) if _WORKER['vet'] else None,
            source_attribution='not_evaluated', novelty='not_evaluated_catalog_blinded', planet_validation='not_evaluated')
        if truth:
            # Coverage is computable even when no candidate was returned.
            probe = grade_signal({'period_days':truth['period_days'],'epoch_btjd':truth['epoch_btjd']},truth,coverage)
            record.update(common_search_scope=probe['common_search_scope'], covered_events=probe['covered_events'])
        if case.get('references'):
            reference_scores = []
            for reference in case['references']:
                expected = reference_truth(reference)
                reference_grades = [grade_signal(c, expected, coverage) for c in candidates]
                probe = grade_signal({'period_days': expected['period_days'], 'epoch_btjd': expected['epoch_btjd']}, expected, coverage)
                reference_scores.append({'name': reference.get('pl_name', reference.get('name')), 'label': reference_label(reference, case['references']),
                    'truth': expected, 'eligible': probe['common_search_scope'], 'covered_events': probe['covered_events'],
                    'strict_detection': any(g['strict_detection'] for g in reference_grades),
                    'retained': retained_status([c for c,g in zip(candidates, reference_grades) if g['strict_detection']], _WORKER.get('review_mode')=='whole') if _WORKER['vet'] else None,
                    'review_retained': any(review_alert(c) for c,g in zip(candidates, reference_grades) if g['strict_detection']) if _WORKER['vet'] else None,
                    'grades': reference_grades})
            record['references'] = reference_scores
    except Exception as error:
        record.update(state='failed', error=type(error).__name__ + ': ' + str(error))
    record.update(wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu, process_id=os.getpid(),
        worker_startup_cpu_seconds=_WORKER.pop('startup_cpu_seconds', 0.),
        peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform=='darwin' else 1024), stages=stages)
    return record


def run(args):
    import resource
    manifest=json.loads(args.manifest.read_text())
    cases=[c for c in manifest['cases'] if (args.partition=='all' or c['partition']==args.partition)
        and (args.kind=='all' or c['kind']==args.kind)]
    cases=sorted(cases,key=lambda c:sha((SEED+':order:'+c['id']).encode()))
    if args.limit: cases=cases[:args.limit]
    if args.output.exists(): raise ValueError('Choose a new run directory')
    args.output.mkdir(parents=True)
    review_mode = ('whole' if getattr(args, 'whole_review', False) else
                   'all' if getattr(args, 'vet_all', False) else 'matched')
    vet = args.vet_matched or review_mode in {'all', 'whole'}
    hashes=source_hashes(args.source)
    info={'version':VERSION,'manifest_sha256':sha(args.manifest.read_bytes()),'scorer_sha256':sha(Path(__file__).read_bytes()),
        'source_sha256':hashes,'source':str(args.source.resolve()),'workers':args.workers,'vet_matched':vet,
        'review_mode':review_mode, 'numerical_scope':'Search, timing fits, frozen covariance review and complete proposal flux checks' if review_mode=='whole' else 'Native numerical search/vetting only',
        'platform':platform.platform(),'python':sys.version,'cases_planned':len(cases),'limitations':LIMITATIONS,
        'worker_mode': 'fresh_process_per_case' if args.cold_workers else 'persistent_process_pool',
        'load_average_start': os.getloadavg(),
        'versions':{p:importlib.metadata.version(p) for p in ('numpy','scipy','astropy','lightkurve','leo-vetter','batman-package')}}
    write(args.output/'plan.json',{**info,'cases':cases})
    (args.output/'scorer.py').write_bytes(Path(__file__).read_bytes())
    started=time.perf_counter();records=[]
    before_children=resource.getrusage(resource.RUSAGE_CHILDREN)
    context=multiprocessing.get_context('spawn')
    with ProcessPoolExecutor(max_workers=args.workers,mp_context=context,initializer=initialize_worker,
        initargs=(str(args.source.resolve()),str(args.output.resolve()),manifest,vet,review_mode),
        **({'max_tasks_per_child': 1} if args.cold_workers else {})) as pool:
        futures={pool.submit(run_case,case):case for case in cases}
        for future in as_completed(futures):
            record=future.result();records.append(record)
            write(args.output/'cases'/(record['id']+'.json'),record)
            if len(records)%25==0 or len(records)==len(cases):
                print(len(records),'/',len(cases),dict(Counter(r['state'] for r in records)),round(time.perf_counter()-started,1),'s',flush=True)
    if source_hashes(args.source)!=hashes: raise ValueError('Source changed during experiment; do not compare')
    if sha(Path(__file__).read_bytes())!=info['scorer_sha256']:
        raise ValueError('Scorer changed during experiment; do not compare')
    elapsed=time.perf_counter()-started
    children=resource.getrusage(resource.RUSAGE_CHILDREN)
    info.update(elapsed_seconds=elapsed,cases_per_hour=len(records)/elapsed*3600 if elapsed else None,
        cpu_seconds=sum(r['cpu_seconds'] for r in records), states=dict(Counter(r['state'] for r in records)),
        process_cpu_seconds=sum(r['cpu_seconds'] + r.get('worker_startup_cpu_seconds', 0.) for r in records),
        reaped_children_cpu_seconds=(children.ru_utime + children.ru_stime - before_children.ru_utime - before_children.ru_stime),
        load_average_end=os.getloadavg(),
        strict_injection_recovery=sum(r.get('strict_detection',False) for r in records if r['kind']=='injection' and r.get('common_search_scope')),
        eligible_injections=sum(r.get('common_search_scope',False) for r in records if r['kind']=='injection'),
        median_case_seconds=statistics.median(r['wall_seconds'] for r in records) if records else None,
        p95_case_seconds=sorted(r['wall_seconds'] for r in records)[min(len(records)-1,int(len(records)*.95))] if records else None,
        cases=sorted(records,key=lambda r:r['id']))
    write(args.output/'report.json',info)


def cluster_interval(host_counts):
    """Paired delta divided by eligible count, resampling independent hosts."""
    import numpy as np
    if not host_counts:
        return None
    hosts = np.array(list(host_counts.values()))
    rng = np.random.default_rng(20261022)
    draws = hosts[rng.integers(len(hosts), size=(2000, len(hosts)))].sum(axis=1)
    return np.quantile(draws[:, 0] / draws[:, 1], [.025, .975]).tolist()


def triggers(record):
    return sum((c.get('snr') or 0) >= 7 and (c.get('transits') or 0) >= 2
               for c in record.get('candidates', []))


def compare(args):
    a,b=[json.loads((p/'report.json').read_text()) for p in (args.baseline,args.experiment)]
    for key in ('manifest_sha256','scorer_sha256','vet_matched'):
        if a[key]!=b[key]:raise ValueError('Paired comparison mismatch: '+key)
    if a.get('review_mode','matched')!=b.get('review_mode','matched'):
        raise ValueError('Paired comparison mismatch: review_mode')
    left,right=[{r['id']:r for r in arm['cases']} for arm in (a,b)]
    if left.keys()!=right.keys():raise ValueError('Paired case IDs differ')
    gains=[];losses=[];mismatches=[];eligibility_mismatches=[]
    counts={}
    for name,arm in [('baseline',a),('experiment',b)]:
        groups={}
        for r in arm['cases']:
            if r['kind']!='injection' or not r.get('common_search_scope'):continue
            c=groups.setdefault(r['partition'],Counter())
            c.update(eligible=1,detected=int(r.get('strict_detection',False)),retained=int(r.get('retained') is True))
        counts[name]={k:{**dict(v), 'retained': v['retained'] if arm['vet_matched'] else None} for k,v in groups.items()}
    for key,x in left.items():
        y=right[key]
        if (x.get('input_sha256'),x.get('coverage_times_sha256'))!=(y.get('input_sha256'),y.get('coverage_times_sha256')):mismatches.append(key)
        if x.get('common_search_scope') != y.get('common_search_scope'):eligibility_mismatches.append(key)
        if x['kind']=='injection' and x.get('common_search_scope'):
            if x.get('strict_detection') and not y.get('strict_detection'):losses.append(key)
            if y.get('strict_detection') and not x.get('strict_detection'):gains.append(key)
    # Resample hosts, not individual injections: shared stellar noise makes the
    # eight realizations per host dependent. The interval describes this corpus.
    paired_hosts = {}
    recovery_partitions = {}
    for key, x in left.items():
        if x['kind'] != 'injection' or not x.get('common_search_scope'):
            continue
        values = paired_hosts.setdefault(x['tic'], [0, 0])
        values[0] += int(bool(right[key].get('strict_detection'))) - int(bool(x.get('strict_detection')))
        values[1] += 1
        partition = recovery_partitions.setdefault(x['partition'], {})
        values = partition.setdefault(x['tic'], [0, 0])
        values[0] += int(bool(right[key].get('strict_detection'))) - int(bool(x.get('strict_detection')))
        values[1] += 1
    interval = cluster_interval(paired_hosts)
    intervals_by_partition = {p: {'hosts': len(v), 'eligible': sum(x[1] for x in v.values()),
                                  'recovery_delta': sum(x[0] for x in v.values()) / sum(x[1] for x in v.values()),
                                  'host_cluster_bootstrap_95pct': cluster_interval(v)}
                              for p, v in recovery_partitions.items()}
    controls = {}
    for name, arm in [('baseline', a), ('experiment', b)]:
        controls[name] = {}
        for kind in ('native', 'inverted', 'block-permuted'):
            rows = [r for r in arm['cases'] if r['kind'] == kind]
            controls[name][kind] = {'curves': len(rows),
                'curves_with_snr7_two_event_trigger': sum(triggers(r) > 0 for r in rows),
                'snr7_two_event_candidates': sum(triggers(r) for r in rows),
                'all_candidates': sum(len(r.get('candidates', [])) for r in rows),
                'by_partition': {partition: {'curves': sum(r['partition'] == partition for r in rows),
                    'curves_with_snr7_two_event_trigger': sum(triggers(r) > 0 for r in rows if r['partition'] == partition),
                    'snr7_two_event_candidates': sum(triggers(r) for r in rows if r['partition'] == partition),
                    'all_candidates': sum(len(r.get('candidates', [])) for r in rows if r['partition'] == partition)}
                    for partition in sorted({r['partition'] for r in rows})},
                'interpretation': 'Unknown real signals; not negative labels' if kind == 'native' else 'Structured control; not field false-positive probability'}
    control_deltas = {}
    for kind in ('native', 'inverted', 'block-permuted'):
        control_deltas[kind] = {}
        for partition in ['all', *sorted({r['partition'] for r in a['cases'] if r['kind'] == kind})]:
            selected = [r for r in a['cases'] if r['kind'] == kind and (partition == 'all' or r['partition'] == partition)]
            signal_hosts, burden_hosts = {}, {}
            for x in selected:
                old, new = triggers(x), triggers(right[x['id']])
                for groups, delta in ((signal_hosts, int(new > 0) - int(old > 0)), (burden_hosts, new - old)):
                    values = groups.setdefault(x['tic'], [0, 0])
                    values[0] += delta
                    values[1] += 1
            control_deltas[kind][partition] = {'curves': len(selected), 'hosts': len(signal_hosts),
                'trigger_rate_delta': sum(v[0] for v in signal_hosts.values()) / len(selected) if selected else None,
                'trigger_rate_delta_host_cluster_95pct': cluster_interval(signal_hosts),
                'trigger_candidates_per_curve_delta': sum(v[0] for v in burden_hosts.values()) / len(selected) if selected else None,
                'trigger_candidates_per_curve_delta_host_cluster_95pct': cluster_interval(burden_hosts)}
    strata = {}
    numeric = {'baseline_candidates': 0, 'identical_search_measurements': 0,
               'baseline_vetted_candidates': 0, 'identical_vetting_metrics': 0,
               'identical_vetting_status': 0, 'mismatches': []}
    fields = ('period_days', 'epoch_btjd', 'duration_hours', 'snr', 'transits', 'depth_ppm')
    for key, x in left.items():
        y = right[key]
        current = {c['rank']: c for c in y.get('candidates', [])}
        for candidate in x.get('candidates', []):
            other = current.get(candidate['rank'], {})
            numeric['baseline_candidates'] += 1
            identical = all(candidate.get(k) == other.get(k) for k in fields)
            numeric['identical_search_measurements'] += int(identical)
            if not identical:
                numeric['mismatches'].append({'case': key, 'rank': candidate['rank']})
            if candidate.get('vetting'):
                numeric['baseline_vetted_candidates'] += 1
                numeric['identical_vetting_metrics'] += int(candidate['vetting'].get('metrics') == (other.get('vetting') or {}).get('metrics'))
                numeric['identical_vetting_status'] += int(candidate['vetting'].get('status') == (other.get('vetting') or {}).get('status'))
        if x['kind'] != 'injection' or not x.get('common_search_scope'):
            continue
        truth = x['truth']
        groups = {'period_days': '<2' if truth['period_days'] < 2 else '2–8' if truth['period_days'] < 8 else '8–15',
                  'duration_hours': '<1' if truth['duration_hours'] < 1 else '1–3' if truth['duration_hours'] < 3 else '3–7',
                  'nominal_depth_ppm': '<400' if truth['nominal_depth_ppm'] < 400 else '400–1600' if truth['nominal_depth_ppm'] < 1600 else '>=1600',
                  'covered_events': '2' if x['covered_events'] == 2 else '3+',
                  'pipeline': x.get('pipeline', 'unknown'),
                  'sector': x['input_id'].split('-')[-1], 'partition': x['partition']}
        for dimension, group in groups.items():
            old, new = bool(x.get('strict_detection')), bool(y.get('strict_detection'))
            for scope in ('all', x['partition']):
                count = strata.setdefault(scope, {}).setdefault(dimension, {}).setdefault(group, Counter())
                count.update(eligible=1, baseline_detected=int(old), experiment_detected=int(new),
                             gains=int(new and not old), losses=int(old and not new))
    result={'baseline_source_sha256':a['source_sha256'],'experiment_source_sha256':b['source_sha256'],
        'manifest_sha256':a['manifest_sha256'],'scorer_sha256':a['scorer_sha256'],'cases':len(left),
        'analysis_sha256': sha(Path(__file__).read_bytes()),
        'input_or_coverage_mismatches':mismatches,'counts':counts,'gains':gains,'losses':losses,
        'eligibility_mismatches': eligibility_mismatches,
        'all_cases_completed': all(r['state'] == 'complete' for arm in (a, b) for r in arm['cases']),
        'wall_speedup':a['elapsed_seconds']/b['elapsed_seconds'],'cpu_speedup':a['cpu_seconds']/b['cpu_seconds'],
        'same_worker_count':a['workers']==b['workers'],'workers':[a['workers'],b['workers']],
        'host_cluster_bootstrap_95pct_recovery_delta': interval,
        'recovery_by_partition': intervals_by_partition,
        'structured_controls': controls, 'paired_control_deltas': control_deltas,
        'strata': strata, 'baseline_candidate_numeric_equivalence': numeric,
        'interpretation':'Measured offline scope only. Every loss requires adjudication; no field planet probability inferred.'}
    write(args.output,result);print(json.dumps({k:v for k,v in result.items() if not k.endswith('sha256')},indent=2))


def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
    p=sub.add_parser('prepare');p.add_argument('--output',type=Path,required=True);p.add_argument('--hosts',type=int,default=500)
    p.add_argument('--sectors',type=int,nargs='+',default=[1,9,37,61,98]);p.add_argument('--injections',type=int,default=8)
    p.add_argument('--download-workers',type=int,choices=(1,2,3,4),default=4)
    p=sub.add_parser('fetch');p.add_argument('--manifest',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--download-workers',type=int,choices=(1,2,3,4),default=4)
    p=sub.add_parser('run');p.add_argument('--source',type=Path,required=True);p.add_argument('--manifest',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--workers',type=int,choices=(1,2,4,8),default=1)
    p.add_argument('--partition',choices=('all','development','tuning','sealed-test'),default='development')
    p.add_argument('--kind',choices=('all','injection','native','inverted','block-permuted'),default='all')
    p.add_argument('--limit',type=int);p.add_argument('--vet-matched',action='store_true')
    p.add_argument('--vet-all',action='store_true',help='Run complete numerical vetting on every realization, without truth-gated shortcuts')
    p.add_argument('--whole-review',action='store_true',help='Also execute frozen covariance review and full flux checks of its proposals; source identity/novelty/FPP remain separate')
    p.add_argument('--cold-workers',action='store_true',help='Fresh process for each case, including scientific imports, to model legacy one-target jobs')
    p=sub.add_parser('compare');p.add_argument('--baseline',type=Path,required=True);p.add_argument('--experiment',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.command=='prepare' and (args.hosts<1 or not 1<=args.injections<=8 or any(s<1 or s>999 for s in args.sectors)):
        parser.error('Invalid bounded corpus settings')
    {'prepare':prepare,'fetch':fetch,'run':run,'compare':compare}[args.command](args)

if __name__=='__main__':main()
