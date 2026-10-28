"""Canonical public inputs and native verification of browser search proposals.

Contributors return peak proposals, never authoritative fluxes, flags or labels.
The original numerical search regenerates photometry on the server. Matching
browser executions can supply the expensive period-grid search; native fixed-
period checks and sampled challenges verify the proposed measurements. A single
executor, disagreement, a failed challenge, and selected audits use a full native
search. These are screening results, never automatic planet validation.
"""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import time
from unittest.mock import patch

import numpy as np

from . import archive, science, search_cache
from .archive import ArchiveError, atomic_json
from .inputs import prepare_curves

MAX_INPUT_BYTES = 64 * 1024**2
MAX_CADENCES = 1_000_000
MAX_TRACE = 12


def checksum(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def prepare_inputs(directory, request):
    """Same public product preference/expansion and pixel-free curve decoder."""
    target, = request['targets']
    if request.get('mask_known'):
        raise ValueError('Only the automatic unmasked survey is available to browser contributors.')
    selection_sectors = ([int(p['sequence_number']) for p in request.get('products', [])]
                         if request.get('cache_rebuild_of') and request.get('products') else request['sectors'])
    products = (archive.select_manifest_products(request['products'], target, selection_sectors, request['source'])
                if request.get('products') else archive.select_products(target, request['sectors'], request['source']))
    coverage = {'requested_sectors': request['sectors'], 'expanded': False}
    try:
        if not request.get('cache_rebuild_of'):
            available = archive.host_products(target, request['source'])
            products, expansion = (archive.expand_products(products, available, extended=True)
                                   if request.get('extended_search') else archive.expand_products(products, available))
            coverage.update(expansion)
    except ArchiveError as error:
        coverage['expansion_error'] = str(error)
    try:
        star = archive.star_details([target]).get(target, {})
    except ArchiveError:
        star = {}
    star = star or {'ra': products[0].get('s_ra'), 'dec': products[0].get('s_dec')}
    paths = [archive.download_product(product) for product in products]
    curves, unavailable = prepare_curves(paths, products, target, request['sectors'])
    if unavailable:
        coverage['unavailable_products'] = unavailable
    if sum(len(curve['time']) for curve in curves) > MAX_CADENCES:
        raise ValueError('This input exceeds the browser cadence budget.')
    known = archive.known_signals(target)
    options = {key: request[key] for key in ('period_min', 'period_max', 'trend_days', 'mask_known', 'source', 'sectors')}
    options.update(reference_sectors=request['sectors'], star=star)
    if request.get('extended_search'):
        options['extended_search'] = True
    if 'max_signals' in request:
        options['max_signals'] = request['max_signals']
    metadata = {'schema': 1, 'target': target, 'options': options, 'star': star, 'known': known,
                'coverage': coverage, 'products': products, 'curves': [curve['metadata'] for curve in curves]}
    arrays = {f'{index}_{name}': np.asarray(curve[name]) for index, curve in enumerate(curves)
              for name in ('time', 'flux', 'raw', 'error', 'sector')}
    arrays['metadata'] = np.asarray(json.dumps(metadata, allow_nan=False))
    directory = Path(directory)
    path = directory / 'browser-inputs.npz'
    temporary = directory / 'browser-inputs.tmp'
    with temporary.open('wb') as output:
        np.savez_compressed(output, **arrays)
    if temporary.stat().st_size > MAX_INPUT_BYTES:
        temporary.unlink()
        raise ValueError('This input exceeds the browser transfer budget.')
    temporary.replace(path)
    return {'sha256': checksum(path), 'bytes': path.stat().st_size,
            'cadences': sum(len(curve['time']) for curve in curves), 'sectors': len(curves)}


def load_inputs(path):
    with np.load(path, allow_pickle=False) as saved:
        metadata = json.loads(str(saved['metadata'].item()))
        curves = [{**{name: saved[f'{index}_{name}'].copy() for name in ('time', 'flux', 'raw', 'error', 'sector')},
                   'metadata': details} for index, details in enumerate(metadata['curves'])]
    return curves, metadata


def validate_trace(trace):
    if not isinstance(trace, list) or not 0 <= len(trace) <= MAX_TRACE:
        raise ValueError('Missing bounded search trace.')
    for peak in trace:
        if not isinstance(peak, dict) or set(peak) != {'period', 'transit_time', 'duration', 'power'}:
            raise ValueError('Unsupported peak proposal.')
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not np.isfinite(value) for value in peak.values()):
            raise ValueError('A proposed measurement is nonfinite.')
        if not .3 <= peak['period'] <= 30 or not 0 < peak['duration'] < peak['period'] or peak['power'] < 0:
            raise ValueError('A proposed measurement is outside the survey scope.')
    return trace


def traces_agree(first, second):
    validate_trace(first); validate_trace(second)
    return len(first) == len(second) and all(
        np.isclose(a[key], b[key], rtol=1e-7, atol=1e-7)
        for a, b in zip(first, second) for key in ('period', 'transit_time', 'duration', 'power'))


def regenerate(curves, metadata, proposals, *, audit=False, seed=0, progress=lambda *_: None):
    """Keep original detrending, masks, candidate statistics and reference search."""
    agreed = len(proposals) >= 2 and bool(proposals[0]) and traces_agree(proposals[0], proposals[1])
    verification = {'method': 'native reference search; native local grid refinement; sampled grid challenges',
                    'executor_agreement': agreed, 'full_native_audit': bool(audit or not agreed),
                    'validated_planet': False, 'grid_exhaustiveness': 'executor agreement and sampling, not a mathematical proof'}
    if audit or not agreed:
        verification['method'] = 'full native period search'
        result = science.search(curves, metadata['known'], metadata['options'], progress)
        return result, verification
    trace, consumed = proposals[0], []
    original_peak = science._peak
    native_remainder = False
    def replay_proposal(model, bands, callback, iteration, maximum):
        if len(consumed) >= len(trace):
            raise ValueError('Browser trace ended before the original search.')
        supplied = trace[len(consumed)]
        frequency = 1 / supplied['period']
        matching = [band for band in bands if 1 / band['high'] - 4 * band['df'] <= frequency <= 1 / band['low'] + 4 * band['df']]
        if not matching:
            raise ValueError('Proposed period/duration is outside the original search grid.')
        # BLS phase-bin resolution depends on the shortest duration in the
        # original group. Checking only the winning duration changes that grid.
        peaks = []
        for band in matching:
            checked = model.power([supplied['period']], band['durations'], objective='snr', oversample=20)
            peaks.append(({key: float(checked[key][0]) for key in ('period', 'transit_time', 'duration', 'power')}, band))
        verified = next(((value, band) for value, band in peaks if all(np.isclose(value[key], supplied[key], rtol=1e-6, atol=1e-7) for key in value)), None)
        if verified is None:
            raise ValueError('A proposed measurement does not match canonical photometry.')
        checked_peak, band = verified
        # Reconstruct the original native coarse-grid neighborhood and its
        # 1,001-point refinement. WASM and native floating-point ties can choose
        # neighboring periods; publishing a client period directly would retain
        # that difference in subsequent masks and candidate measurements.
        periods = np.asarray(band['periods'])
        nearby = periods[np.abs(1 / periods - frequency) <= 4 * band['df']]
        if not len(nearby):
            raise ValueError('The proposed peak has no native grid neighborhood.')
        coarse = model.power(nearby, band['durations'], objective='snr', oversample=10)
        center = float(coarse.period[int(np.argmax(coarse.power))])
        low = max(1 / bands[-1]['high'], 1 / center - 2 * band['df'])
        high = min(1 / bands[0]['low'], 1 / center + 2 * band['df'])
        durations = band['durations'][band['durations'] < 1 / high]
        refined = model.power(1 / np.linspace(low, high, 1001), durations, objective='snr', oversample=20)
        index = int(np.argmax(refined.power))
        peak = {key: float(refined[key][index]) for key in ('period', 'transit_time', 'duration', 'power')}
        if peak['power'] + 1e-5 * max(1, checked_peak['power']) < checked_peak['power']:
            raise ValueError('The native refinement did not reproduce the proposed peak strength.')
        rng = np.random.default_rng(seed + len(consumed))
        samples = [[peak['period'], peak['power']]] if iteration == 0 else []
        for band in bands:
            indices = np.unique(rng.integers(0, len(band['periods']), size=min(8, len(band['periods']))))
            periods = np.asarray(band['periods'])[indices]
            diagnostic = model.power(periods, band['durations'], objective='snr', oversample=10)
            if float(np.max(diagnostic.power)) > peak['power'] * 1.0001 + 1e-6:
                raise ValueError('Independent grid samples exceed the contributed peak.')
            if iteration == 0:
                samples.extend([[float(period), float(power)] for period, power in zip(periods, diagnostic.power)])
        consumed.append(peak)
        return peak, samples
    def replay(model, bands, callback, iteration, maximum):
        nonlocal native_remainder
        if not native_remainder:
            try:
                return replay_proposal(model, bands, callback, iteration, maximum)
            except (ValueError, RuntimeError, FloatingPointError) as error:
                # Native refinement can change an earlier mask at floating-
                # point ties. A later browser proposal then belongs to a
                # different residual curve. Search this and all remaining
                # iterations natively, keeping the already computed reference
                # lane and canonical detrending instead of restarting both.
                native_remainder = True
                verification.update(full_native_audit=not consumed, partial_native_fallback=bool(consumed),
                    native_from_attempt=iteration + 1, proposal_disagreement=str(error),
                    method='full native period search' if not consumed else
                    'native reference search; checked browser peaks; remaining period grids searched natively')
        return original_peak(model, bands, callback, iteration, maximum)
    def uncached(curves, known, options, callback, compute):
        return compute(curves, known, options, callback)
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.object(science, '_peak', replay))
            stack.enter_context(patch.object(search_cache, 'cached_enhanced_search', uncached))
            result = science.search(curves, metadata['known'], metadata['options'], progress)
        if result.get('analysis_lanes', {}).get('enhanced', {}).get('status') in {'failed', 'unavailable'}:
            # science.search deliberately preserves reference detections when
            # supplemental work fails. A truncated replay must still trigger a
            # full native audit, even if it consumed every supplied proposal.
            raise ValueError('The contributed trace did not complete the expanded search.')
        if len(consumed) != len(trace) and not native_remainder:
            raise ValueError('Browser trace has unused scientific steps.')
        verification['checked_browser_peaks'] = len(consumed)
        verification['periodogram'] = ('Native peak-preserving display of the full period search' if not consumed else
                                      'Independent native samples plus verified peaks; not the full contributed periodogram')
        return result, verification
    except (ValueError, RuntimeError, FloatingPointError) as error:
        # Never publish client flux/flags or trust a failed measurement. Preserve
        # the original proposal for audit and compute an authoritative search.
        verification.update(full_native_audit=True, partial_native_fallback=False, method='full native period search',
                            proposal_disagreement=str(error))
        return science.search(curves, metadata['known'], metadata['options'], progress), verification


def finish(directory, request, progress):
    from .cadence import write_curve, write_table
    from .process import finish_tce_checks
    from .reports import build_reports
    directory = Path(directory)
    path = directory / 'browser-inputs.npz'
    if checksum(path) != request['browser_inputs']['sha256']:
        raise ValueError('Canonical contribution inputs changed.')
    curves, metadata = load_inputs(path)
    proposed = json.loads((directory / 'browser-proposals.json').read_text())
    traces = [validate_trace(item['trace']) for item in proposed]
    result, verification = regenerate(curves, metadata, traces, audit=request.get('browser_audit', False),
                                      seed=request['browser_challenge_seed'], progress=progress)
    target = metadata['target']
    result['cadence_evidence'] = write_curve(directory, target, result['columns'], result.pop('csv_data'),
                                             {'products': [curve['metadata'] for curve in curves]})
    for lane, values in result.pop('lane_data', {}).items():
        saved = write_table(directory / f'curve-{target}-{lane}.npz', values['columns'], values['rows'], {'analysis_lane': lane})
        result['analysis_lanes'][lane]['cadence_evidence'] = saved
    result.update(tic=target, created_at=time.time(), selected_products=metadata['products'],
        products=[curve['metadata'] for curve in curves], options={key:request[key] for key in
        ('period_min','period_max','trend_days','mask_known','source','sectors')}, known=metadata['known'], star=metadata['star'],
        browser_contribution={**verification, 'executors': len(traces),
        'input_sha256': request['browser_inputs']['sha256']})
    result['initial_coverage'] = {'archive_selection': metadata['coverage'], **(result.get('initial_coverage') or {})}
    progress(90, 'Checking contributed signals with LEO-Vetter')
    build_reports(directory, result, render=False)
    finish_tce_checks(directory, result)
    if request.get('survey') and request.get('shared'):
        from .covariance.pipeline import apply as apply_covariance_review
        apply_covariance_review(result, curves, request)
    result['followup'] = {'status': 'pending', 'reason': 'Additional-sector and source checks are scheduled separately.'}
    atomic_json(directory / f'result-{target}.json', result)
    atomic_json(directory / 'outcome.json', {'state': 'complete', 'message': 'Contributed search checked', 'errors': {}})
