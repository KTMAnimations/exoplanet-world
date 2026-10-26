"""Fixed-ephemeris measurements in previously unused sectors, without a new search."""
from __future__ import annotations

import hashlib
import json
import time

import numpy as np
from astropy.timeseries import BoxLeastSquares

from .archive import ArchiveError, atomic_json, download_product, observations, select_products, valid_light_curve
from .science import detrend, load_curve, phase, candidate_mask
from .cadence import write_table
from .reports import json_numbers
from .catalog_policy import followup_eligible
from .timing_refinement import selected_candidates, companion_candidates


def measure(curve, candidate, companions=()):
    period, epoch, duration = candidate['period_days'], candidate['epoch_btjd'], candidate['duration_hours'] / 24
    mask = candidate_mask(curve['time'], [candidate, *companions])
    excluded = candidate_mask(curve['time'], companions, exclude_rank=candidate.get('rank'))
    trend = detrend(curve['time'], curve['flux'], curve['sector'], 2., mask)
    model = BoxLeastSquares(curve['time'][~excluded], (curve['flux'] / trend)[~excluded], (curve['error'] / trend)[~excluded])
    stats = model.compute_stats(period, duration, epoch)
    return {'method': 'astropy.timeseries.BoxLeastSquares.compute_stats', 'period_days': period, 'epoch_btjd': epoch,
            'duration_days': duration, 'stats': json_numbers(stats), 'refit': False,
            'excluded_companion_ranks': [c['rank'] for c in companions if c.get('rank') != candidate.get('rank')],
            'interpretation': 'Fixed-ephemeris measurement, not planet validation. Timing uncertainty and aliases are not propagated; an absent dip is not a definitive rejection.'}


def check_other_sectors(directory, result, sectors=None, eligible_ranks=None):
    # Unresolved published detections are eligible too. Confirmed planets,
    # identified false positives and measured flux concerns are excluded.
    representatives = selected_candidates(result['candidates'])
    candidates = [c for c in (result['candidates'] if eligible_ranks is not None else representatives)
                  if (c['rank'] in eligible_ranks if eligible_ranks is not None else followup_eligible(c))]
    if not candidates:
        result['followup'] = {'status': 'not_requested', 'reason': 'No unresolved signal awaiting additional photometry'}
        return
    recorded_coverage = result.get('reference_covered_sectors', []) + result.get('enhanced_covered_sectors', [])
    training = set(recorded_coverage) if 'reference_covered_sectors' in result or 'enhanced_covered_sectors' in result else {p['sector'] for p in result['products']}
    from .covariance.policy import REVIEW_VERSIONS
    training_by_rank = {}
    for candidate in candidates:
        review = candidate.get('covariance_review', {})
        reference = review.get('source_sectors') if review.get('version') in REVIEW_VERSIONS else None
        training_by_rank[candidate['rank']] = set(reference) if reference else training
    # A reference-only hypothesis has not used the supplemental photons as
    # model inputs. Other exploratory searches may have inspected them; record
    # that exposure explicitly instead of withholding useful recurrence data.
    used_by_all = set.intersection(*training_by_rank.values())
    prediction = {'recorded_at': time.time(), 'tic': result['tic'], 'training_products': [p for p in result['products'] if p['sector'] in training],
                  'training_sectors_by_rank': {str(rank): sorted(sectors) for rank, sectors in training_by_rank.items()},
                  'previously_searched_sectors': sorted(training),
                  'scope': 'Fixed timing tests in exposures not used by each selected hypothesis. Previously searched supplemental sectors are identified; these are additional exposures, not a sealed blind-validation sample.',
                  'signals': [{k: c[k] for k in ('rank', 'period_days', 'epoch_btjd', 'duration_hours')} for c in candidates]}
    serialized = json.dumps(prediction, sort_keys=True, allow_nan=False).encode()
    # Persist before the held-out sector download. This is a private audit record,
    # not a public timestamp or an independent research team's replication.
    atomic_json(directory / f"prediction-{result['tic']}.json", prediction)
    result['followup'] = {'status': 'checking', 'prediction_sha256': hashlib.sha256(serialized).hexdigest(), 'prediction': prediction, 'sectors': [], 'errors': []}
    try:
        if sectors is None:
            payload = observations(result['tic'], source='auto', size=500)
            if int(payload.get('paging', {}).get('pagesFiltered', 1)) > 1:
                raise ArchiveError('The archive listing exceeds this follow-up pass; coverage is incomplete.')
            available = sorted({int(r['sequence_number']) for r in payload['data'] if valid_light_curve(r)} - used_by_all)
            selected = available[-2:]
        else:
            available = sorted(set(sectors) - used_by_all)
            selected = available[:2]
        result['followup']['available_sectors'] = available
        result['followup']['unexamined_sectors'] = [s for s in available if s not in selected]
        for sector in selected:
            try:
                product = select_products(result['tic'], [sector], 'auto')[0]
                curve = load_curve(download_product(product), product, result['tic'])
                applicable = [c for c in candidates if sector not in training_by_rank[c['rank']]]
                entry = {'sector': sector, 'product': curve['metadata'], 'previously_searched': sector in training,
                         'signals': [{'rank': c['rank'], **measure(curve, c, companion_candidates(result['candidates'], c))} for c in applicable]}
                result['followup']['sectors'].append(entry)
                # Raw retained corrected data are sufficient to repeat the fixed
                # ephemeris measurement with the recorded flattening parameters.
                write_table(directory / f"heldout-{result['tic']}-{sector}.npz", ['time_btjd', 'corrected_normalized', 'flux_error'],
                            np.column_stack([curve['time'], curve['flux'], curve['error']]), curve['metadata'])
            except (ArchiveError, ValueError) as exc:
                result['followup']['errors'].append({'sector': sector, 'message': str(exc)})
        result['followup']['status'] = 'measured' if result['followup']['sectors'] else 'unavailable' if selected else 'waiting_for_data'
    except (ArchiveError, ValueError) as exc:
        result['followup'].update(status='unavailable', reason=str(exc))
