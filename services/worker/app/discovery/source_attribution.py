"""Local source evidence with explicit uncertainty and incomplete-data states.

Bootstrap errors and shifted-phase controls describe this cutout. They are not
an externally validated false-positive probability or a planetary probability.
"""
from __future__ import annotations
import numpy as np

POLICY = {'version': 'difference-source-1', 'bootstrap_unit': 'observed transit event',
          'bootstrap_samples': 256, 'phase_controls': 64, 'minimum_events': 3,
          'reference': 'https://arxiv.org/abs/1401.1240',
          'interpretation': 'Local difference-image uncertainty and shifted-phase controls; source-screen thresholds are not population calibrated. Unresolved companions and WCS systematics remain possible.'}


def centroid(image, variance=None):
    """Fixed 3x3 support around the brightest difference pixel, positive weights."""
    image = np.asarray(image, dtype=float)
    if not np.isfinite(image).any() or np.nanmax(image) <= 0:
        return None
    iy, ix = np.unravel_index(np.nanargmax(image), image.shape)
    yy, xx = np.indices(image.shape)
    keep = (abs(xx - ix) <= 1) & (abs(yy - iy) <= 1)
    weights = np.where(keep & np.isfinite(image), np.maximum(image, 0), 0)
    if weights.sum() <= 0:
        return None
    return np.array([(xx * weights).sum(), (yy * weights).sum()]) / weights.sum()


def event_images(time, cube, valid, period, epoch, duration):
    from .science import phase
    ph = phase(time, period, epoch)
    cycles = np.rint((time - epoch) / period).astype(int)
    inside = valid & (abs(ph) < duration * .4)
    outside = valid & (abs(ph) > duration) & (abs(ph) < duration * 2)
    images, variances = [], []
    for cycle in np.unique(cycles[inside]):
        a, b = inside & (cycles == cycle), outside & (cycles == cycle)
        if a.sum() < 3 or b.sum() < 6:
            continue
        images.append(np.nanmean(cube[b], axis=0) - np.nanmean(cube[a], axis=0))
        variances.append(np.nanvar(cube[a], axis=0, ddof=1) / a.sum() + np.nanvar(cube[b], axis=0, ddof=1) / b.sum())
    return np.asarray(images), np.asarray(variances), inside, outside


def localize(time, cube, valid, candidate, companions=(), seed=817):
    from .science import candidate_mask
    p, e, d = candidate['period_days'], candidate['epoch_btjd'], candidate['duration_hours'] / 24
    valid = valid & ~candidate_mask(time, companions, exclude_rank=candidate.get('rank'))
    images, variances, inside, outside = event_images(time, cube, valid, p, e, d)
    if not len(images):
        raise ValueError('No event has enough in-transit and local baseline pixels.')
    difference, variance = np.mean(images, axis=0), np.sum(variances, axis=0) / len(images)**2
    center = centroid(difference)
    rng = np.random.default_rng(seed)
    samples = []
    if len(images) >= POLICY['minimum_events']:
        for _ in range(POLICY['bootstrap_samples']):
            sample = centroid(np.mean(images[rng.integers(0, len(images), len(images))], axis=0))
            if sample is not None:
                samples.append(sample)
    covariance = np.cov(np.asarray(samples).T) if len(samples) >= 32 else None
    # Match-filter-free control statistic uses the maximum 3x3 positive sum,
    # applying precisely the same localization procedure to shifted epochs.
    def strength(image, var):
        point = centroid(image)
        if point is None:
            return 0.
        yy, xx = np.indices(image.shape)
        aperture = (abs(xx - point[0]) <= 1.5) & (abs(yy - point[1]) <= 1.5)
        denominator = np.sqrt(np.nansum(var[aperture]))
        return float(np.nansum(image[aperture]) / denominator) if denominator > 0 else 0.
    observed = strength(difference, variance)
    controls = []
    control_valid = valid & ~candidate_mask(time, [candidate], padding=1.5)
    # Deterministic uniform phase offsets retain the original cadence ordering,
    # local instrumental correlations and gap structure.
    for fraction in np.linspace(.05, .95, POLICY['phase_controls']):
        im, va, _, _ = event_images(time, cube, control_valid, p, e + fraction * p, d)
        if len(im) >= max(1, len(images) - 1):
            controls.append(strength(np.mean(im, axis=0), np.sum(va, axis=0) / len(im)**2))
    probability = (1 + sum(v >= observed for v in controls)) / (len(controls) + 1) if controls else None
    return {'centroid': center, 'centroid_covariance': covariance, 'difference': difference,
            'uncertainty': np.sqrt(variance), 'mean': np.nanmean(cube[outside], axis=0),
            'in_cadences': int(inside.sum()), 'out_cadences': int(outside.sum()),
            'event_count': len(images), 'event_differences': images,
            'bootstrap_valid': len(samples), 'bootstrap_samples': POLICY['bootstrap_samples'],
            'control_strengths': controls, 'difference_strength': observed, 'phase_control_tail_fraction': probability,
            'uncertainty_scope': 'Event bootstrap; does not include WCS registration error, unresolved blends or PRF model uncertainty',
            'policy': POLICY}


def evaluate_source_attribution(pixel_summary, target, neighbors, *, calibration=None):
    answer = {'status': 'unresolved', 'localization': 'unavailable', 'policy': POLICY,
              'calibrated_planet_probability': None, 'calibration': calibration,
              'reason': 'Source evidence is incomplete', 'neighbors': []}
    point = pixel_summary.get('centroid')
    covariance = pixel_summary.get('centroid_covariance')
    if point is None or target is None or covariance is None:
        return answer
    covariance = np.asarray(covariance, dtype=float)
    if covariance.shape != (2, 2) or not np.all(np.isfinite(covariance)) or np.min(np.linalg.eigvalsh(covariance)) <= 0:
        answer['reason'] = 'Localization covariance is singular or unavailable'
        return answer
    inverse = np.linalg.inv(covariance)
    def distance(position):
        delta = np.asarray(point) - np.asarray(position)
        return float(delta @ inverse @ delta)
    target_distance = distance(target)
    for neighbor in neighbors:
        if neighbor.get('pixel') is not None:
            answer['neighbors'].append({**neighbor, 'localization_mahalanobis2': distance(neighbor['pixel'])})
    answer.update(target_mahalanobis2=target_distance, covariance_pixels=covariance.tolist())
    tail = pixel_summary.get('phase_control_tail_fraction')
    if pixel_summary.get('event_count', 0) < POLICY['minimum_events'] or len(pixel_summary.get('control_strengths', [])) < 32 or tail is None or tail > .05:
        answer['reason'] = 'Insufficient repeated-event or shifted-phase control support'
        return answer
    plausible = [n for n in answer['neighbors'] if n['localization_mahalanobis2'] <= 9 and not n.get('is_target')]
    if target_distance <= 9 and not plausible:
        answer.update(localization='consistent_with_target', reason='Difference centroid agrees with target in the event-bootstrap covariance; external calibration and unresolved-source checks remain required')
    elif target_distance > 9 and plausible:
        answer.update(localization='possible_nearby_source', reason='A Gaia neighbor is more consistent with the difference centroid than the target')
    else:
        answer.update(localization='ambiguous', reason='Difference localization does not uniquely identify a catalogued source')
    # No hard pass from a hand-picked sigma threshold. A future externally
    # calibrated release must be versioned and independently tested first.
    return answer
