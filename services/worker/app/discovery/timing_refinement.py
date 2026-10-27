"""Independently measure a strong signal at its existing blind transit fit.

Original search candidates and their complete diagnostics remain available.
Each additional hypothesis uses the original photons and companion masks, and
must pass its own full checks. Catalogue timing never proposes a refinement.
"""
from copy import deepcopy
import math

import numpy as np

VERSION = 'blind-native-timing-refinement-1'
EPHEMERIS = ('period_days', 'epoch_btjd', 'duration_hours')


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def proposal(candidate, bounds, times):
    vetting = candidate.get('vetting', {})
    if (candidate.get('timing_refinement') or vetting.get('status') == 'clear'
            or candidate.get('analysis_lane') not in {'baseline', 'enhanced'}):
        return None
    metrics, thresholds = vetting.get('metrics', {}), vetting.get('thresholds', {})
    strength = thresholds.get('MES')
    if (not finite(strength) or strength <= 0
            or any(not finite(metrics.get(k)) or metrics[k] < strength for k in ('MES', 'new_MES'))):
        return None
    period, epoch, duration = (metrics.get('transit_' + k) for k in ('per', 'epo', 'dur'))
    if (not all(finite(v) for v in (period, epoch, duration))
            or not bounds[0] <= period <= bounds[1] or not 0 < duration < period):
        return None
    shift = abs((epoch - candidate['epoch_btjd'] + candidate['period_days'] / 2)
                % candidate['period_days'] - candidate['period_days'] / 2)
    shift += np.ptp(times) * abs(period / candidate['period_days'] - 1)
    if shift < .1 * candidate['duration_hours'] / 24 and abs(duration * 24 / candidate['duration_hours'] - 1) < .1:
        return None
    fitted = dict(period_days=period, epoch_btjd=epoch, duration_hours=duration * 24)
    # Group only the same observed event sequence. A distant local-fit solution
    # cannot replace the original signal or masquerade as its companion mask.
    from .science import same_signal
    return fitted if same_signal(candidate, fitted, times) else None


def mask_origin(candidate, candidates):
    """Validate the immutable parent defining a refined hypothesis's masks."""
    receipt = candidate.get('timing_refinement')
    if receipt is None:
        return candidate['rank']
    if not isinstance(receipt, dict):
        raise ValueError('Fitted timing has inconsistent photon/mask lineage')
    parents = [c for c in candidates if c['rank'] == receipt.get('origin_rank') and not c.get('timing_refinement')]
    if (receipt.get('version') != VERSION or len(parents) != 1
            or receipt.get('original_ephemeris') != {k: parents[0][k] for k in EPHEMERIS}
            or receipt.get('fitted_ephemeris') != {k: candidate[k] for k in EPHEMERIS}
            or not finite(receipt.get('duration_days')) or receipt['duration_days'] <= 0
            or receipt['duration_days'] * 24 != candidate['duration_hours']
            or candidate.get('analysis_lane') != parents[0].get('analysis_lane')
            or candidate.get('lane_rank') != parents[0].get('lane_rank')):
        raise ValueError('Fitted timing has inconsistent photon/mask lineage')
    return parents[0]['rank']


def review_groups(candidates):
    """One complete assessment per signal; keep every hypothesis in raw results."""
    from .covariance.policy import REVIEW_VERSIONS
    groups, roots, event_groups = {}, [], {}
    by_rank = {c['rank']: c for c in candidates}
    for candidate in candidates:
        try:
            origin = mask_origin(candidate, candidates)
        except (ValueError, KeyError, TypeError):
            origin = candidate['rank']
        roots.append((candidate, origin))
        review = candidate.get('covariance_review', {})
        group = review.get('event_group_rank')
        anchor = by_rank.get(group, {}).get('covariance_review', {})
        if (review.get('version') in REVIEW_VERSIONS and anchor.get('version') == review['version']
                and anchor.get('event_group_rank') == group
                and anchor.get('source_sectors') == review.get('source_sectors')):
            event_groups[origin] = group
    for candidate, origin in roots:
        groups.setdefault(event_groups.get(origin, origin), []).append(candidate)
    strength = {'clear': 0, 'not_evaluated': 1, 'concern': 2}
    answer = []
    for origin, group in groups.items():
        # Preserve the calibrated union's decision, selecting one entire
        # assessment from those that alerted. Never mix checks across fits.
        alerted = [c for c in group if c.get('covariance_review', {}).get('version') in REVIEW_VERSIONS
                   and c['covariance_review'].get('alert') is True]
        qualified = [c for c in alerted if finite(c['covariance_review'].get('score'))]
        # Equal-status assessments should use the existing review ranking,
        # rather than accidentally preferring whichever fit was appended first.
        # Keep one whole assessment; the score is not a timing uncertainty.
        selected = min(qualified or alerted or group, key=lambda c: (
            strength.get(c.get('vetting', {}).get('status'), 3),
            -c['covariance_review']['score'] if qualified else 0))
        answer.append((origin, selected, group))
    return answer


def selected_candidates(candidates):
    return [selected for _origin, selected, _group in review_groups(candidates)]


def companion_candidates(candidates, target):
    """A signal's own alternative timing must never mask its transits."""
    return [target if any(c['rank'] == target['rank'] for c in group) else selected
            for _origin, selected, group in review_groups(candidates)]


def append_refinements(result, prepared, *, vetter=None):
    from .reports import vet_candidate
    from .science import vet_signal
    bounds = result.get('searched_period_days')
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 2 or not all(finite(v) for v in bounds):
        return {}
    originals = [c for c in result['candidates'] if not c.get('timing_refinement')
                 and c.get('covariance_review', {}).get('origin') != 'covariance']
    existing = {c['timing_refinement']['origin_rank'] for c in result['candidates'] if c.get('timing_refinement')}
    context = {**result, 'candidates': originals}
    additions, lightcurves, attempts = [], {}, []
    for original in originals:
        if original['rank'] in existing:
            continue
        data = prepared.get(original.get('analysis_lane'))
        if data is None:
            continue
        fitted = proposal(original, bounds, data['time_btjd'])
        if fitted is None:
            continue
        candidate = deepcopy(original)
        candidate.pop('vetting', None)
        candidate.update(fitted, epoch_bjd_tdb=fitted['epoch_btjd'] + 2457000,
                         rank=max(c['rank'] for c in result['candidates']) + len(additions) + 1, figures=[])
        candidate['timing_refinement'] = {'version': VERSION, 'origin_rank': original['rank'],
            'original_ephemeris': {k: original[k] for k in EPHEMERIS}, 'fitted_ephemeris': dict(fitted),
            'duration_days': original['vetting']['metrics']['transit_dur'],
            'photometry_policy': 'Original filtered lane and original companion masks',
            'source': 'Blind native transit fit; full checks independently recomputed'}
        tlc = (vetter or vet_candidate)(data, candidate, context)
        attempt = {'origin_rank': original['rank'], 'fitted_ephemeris': fitted,
                   'state': 'evaluated' if tlc is not None else 'not_evaluated'}
        attempts.append(attempt)
        if tlc is None:
            attempt['reason'] = candidate['vetting'].get('reason', 'Native checks unavailable')
            continue
        indices = np.searchsorted(data['time_btjd'], tlc.time)
        if np.any(indices >= len(data)) or not np.array_equal(data['time_btjd'][indices], tlc.time):
            raise ValueError('Fitted evaluation changed its source photons')
        measured = vet_signal(tlc.time, tlc.flux, tlc.flux_err, data['sector'][indices],
                              fitted['period_days'], fitted['epoch_btjd'], tlc.dur, result['known'])
        candidate.update(measured)
        additions.append(candidate)
        lightcurves[candidate['rank']] = tlc
    result['candidates'].extend(additions)
    result['timing_refinement'] = {'version': VERSION, 'attempts': attempts, 'added_hypotheses': len(additions),
        'policy': 'Original detections retained; every fitted hypothesis receives independent native flux checks'}
    return lightcurves
