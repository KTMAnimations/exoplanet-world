"""Optional execution shortcut for an already-failed published flux check.

Keep hypotheses and photons. Only finite MES below LEO's unchanged threshold
can short-circuit further diagnostics; this is not a nonplanet classification.
The skipped checks remain explicitly unevaluated. Strong or unsupported cases
use the original complete implementation. No BLS-SNR surrogate is used.
"""
from copy import deepcopy
import hashlib
from importlib.metadata import version
import inspect
import math

from . import reports
from . import fitted_vetting

VERSION = 'leo-weak-short-circuit-1'
EXPECTED_WEAK = 'd3be27c147897ec4c47069cdcbdb32343827e227af68b6ce70a2b3f85549dbf7'
EXPECTED_FLUX = 'f4a9faf3d864a42abfacb22557ad375c4e66f6e824cafc62b6f4daae1b852caf'


def supported():
    from leo_vetter import thresholds, main
    try:
        return (version('leo-vetter') == '1.2.0'
                and hashlib.sha256(inspect.getsource(thresholds.weak).encode()).hexdigest() == EXPECTED_WEAK
                and hashlib.sha256(inspect.getsource(main.TCELightCurve.compute_flux_metrics).encode()).hexdigest() == EXPECTED_FLUX)
    except (OSError, TypeError):
        return False


def weak_result(data, candidate, context):
    """Return a proven weak-check failure, or defer to full native vetting."""
    from leo_vetter import thresholds
    if not supported():
        return None
    try:
        lightcurve = reports.candidate_lightcurve(data, {**candidate, '_tic': context['tic']},
            context['candidates'], context.get('analysis_lanes', {}).get('enhanced', {}).get('signals'))
        lightcurve.get_SES_MES()
        mes = lightcurve.metrics.get('MES')
        if mes is None or not math.isfinite(mes):
            return None
        flag, message = thresholds.weak(lightcurve.metrics, thresholds._default_thresholds)
        if not flag:
            return None
    except Exception:
        # Preserve the original failure handling rather than convert an
        # unsuccessful preliminary calculation into a scientific rejection.
        return None
    return {'status': 'concern', 'reason': message.removeprefix('FA: '),
            'checks': [{'test': 'weak', 'status': 'concern', 'description': message.removeprefix('FA: '),
                        'missing_metrics': []}],
            'metrics': reports.json_numbers(lightcurve.metrics),
            'thresholds': dict(thresholds._default_thresholds),
            'execution_policy': VERSION, 'remaining_checks': 'not_evaluated',
            'flux_scope': 'Published weak check only; remaining flux diagnostics deferred after this failure.',
            'pixel_status': 'not_evaluated', 'validation_status': 'not_evaluated',
            'ses_mes_execution': getattr(lightcurve, 'ses_mes_execution', 'LEO-Vetter upstream')}


def vet_candidate(data, candidate, context):
    weak = weak_result(data, candidate, context)
    if weak is not None:
        candidate['vetting'] = weak
        return None
    return reports.vet_candidate(data, candidate, context)


def vet_fitted_hypotheses(data, candidates, timing_fits, context):
    """Keep the original fitted ephemeris and companion-mask policy exactly."""
    by_rank = {c['rank']: c for c in candidates}
    ranks = [r['original_rank'] for r in timing_fits]
    if len(by_rank) != len(candidates) or len(set(ranks)) != len(ranks) or not set(ranks) <= set(by_rank):
        raise ValueError('Fit ranks must be distinct and refer to distinct original candidates.')
    output = []
    for record in timing_fits:
        rank, fit = record['original_rank'], record['fit']
        weak = None
        if fitted_vetting.valid_ephemeris(fit):
            candidate = deepcopy(by_rank[rank])
            candidate.pop('vetting', None)
            candidate.update({k: fit[k] for k in fitted_vetting.EPHEMERIS})
            candidate['epoch_bjd_tdb'] = candidate['epoch_btjd'] + 2457000
            companions = [candidate if c['rank'] == rank else deepcopy(c) for c in candidates]
            weak = weak_result(data, candidate, {**context, 'candidates': companions})
        if weak is None:
            output.extend(fitted_vetting.vet_fitted_hypotheses(data, candidates, [record], context))
        else:
            output.append({'version': fitted_vetting.VERSION, 'original_rank': rank,
                'original_ephemeris': {k: by_rank[rank][k] for k in fitted_vetting.EPHEMERIS},
                'companion_policy': 'Unchanged original hypotheses and masks', 'state': 'evaluated',
                'fitted_ephemeris': {k: fit[k] for k in fitted_vetting.EPHEMERIS}, 'vetting': weak})
    return output
