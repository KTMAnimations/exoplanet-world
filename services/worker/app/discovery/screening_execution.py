"""Optional execution shortcut for an already-failed published flux check.

Keep hypotheses and photons. Only finite MES below LEO's unchanged threshold
can short-circuit further diagnostics; this is not a nonplanet classification.
The skipped checks remain explicitly unevaluated. Strong or unsupported cases
use the original complete implementation. No BLS-SNR surrogate is used.
"""
import hashlib
from importlib.metadata import version
import inspect
import math

from . import reports
from . import fitted_vetting

VERSION = 'leo-weak-short-circuit-2'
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


def _precheck(data, candidate, context):
    """Return a weak failure or the same successfully prepared light curve."""
    from leo_vetter import thresholds
    if not supported():
        return None, None
    try:
        lightcurve = reports.candidate_lightcurve(data, {**candidate, '_tic': context['tic']},
            context['candidates'], context.get('analysis_lanes', {}).get('enhanced', {}).get('signals'))
        measure = getattr(lightcurve, 'weak_check_metrics', None)
        metrics = measure() if callable(measure) else None
        if metrics is None:
            lightcurve.get_SES_MES()
            metrics = lightcurve.metrics
        mes = metrics.get('MES')
        if mes is None or not math.isfinite(mes):
            return None, None
        flag, message = thresholds.weak(metrics, thresholds._default_thresholds)
        if not flag:
            return None, lightcurve
    except Exception:
        # Preserve the original failure handling rather than convert an
        # unsuccessful preliminary calculation into a scientific rejection.
        return None, None
    return {'status': 'concern', 'reason': message.removeprefix('FA: '),
            'checks': [{'test': 'weak', 'status': 'concern', 'description': message.removeprefix('FA: '),
                        'missing_metrics': []}],
            'metrics': reports.json_numbers(metrics),
            'thresholds': dict(thresholds._default_thresholds),
            'execution_policy': VERSION, 'remaining_checks': 'not_evaluated',
            'flux_scope': 'Published weak check only; remaining flux diagnostics deferred after this failure.',
            'pixel_status': 'not_evaluated', 'validation_status': 'not_evaluated',
            'ses_mes_execution': getattr(lightcurve, 'ses_mes_execution', 'not_evaluated; exact weak-check metrics only')}, None


def vet_candidate(data, candidate, context):
    weak, lightcurve = _precheck(data, candidate, context)
    if weak is not None:
        candidate['vetting'] = weak
        return None
    if lightcurve is None:
        return reports.vet_candidate(data, candidate, context)
    return reports.vet_candidate(data, candidate, context, _prepared_lightcurve=lightcurve)


def vet_fitted_hypotheses(data, candidates, timing_fits, context):
    """Keep the original fitted ephemeris and companion-mask policy exactly."""
    return fitted_vetting.vet_fitted_hypotheses(data, candidates, timing_fits, context,
                                              vetter=vet_candidate)
