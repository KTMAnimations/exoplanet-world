"""Fixed review priorities; neither a planet verdict nor a calibrated probability.

Artifact owners must verify measurement/input/model lineage before calling.
No catalogue identities, labels or expected ephemerides enter this decision.
All detections remain available, including those outside the model's domain.
"""
import math

from app.discovery.vetting_policy import POLICY as MONITORING_POLICY, two_intact_transits

VERSION = 'joint-flux-raven-review-2'
MODEL_THRESHOLD = .5
SCENARIOS = frozenset(('BEB', 'NSFP', 'HEB', 'EB', 'NHEB', 'NEB', 'NTP', 'HTP'))
FLUX_CHECKS = frozenset((
    'weak', 'invalid_transits', 'bad_shape', 'non_unique', 'chases', 'dmm',
    'single_event', 'bad_fit', 'sinusoidal', 'unphysical_duration', 'asymmetric',
    'chi', 'data_gapped', 'odd_even', 'vshaped', 'large', 'secondary',
))


def finite_probability(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and 0 <= value <= 1)


def decide(vetting, assessment):
    """Keep flux evidence, model evidence and review priority distinct.

    A full flux pass, an above-threshold model score, or two intact events with
    every other native check clear retains a review alert.
    Agreement raises priority. Conflicts cannot silently delete a candidate.
    A below-threshold model plus a measured flux concern lowers priority, but
    does not assert that the star has no planet. Missing evidence is unresolved.
    """
    state = assessment.get('state', 'pending')
    if state not in ('assessed', 'incomplete', 'unsupported', 'pending'):
        raise ValueError('Unknown native model assessment state')
    score = None
    if state == 'assessed':
        values = assessment.get('result', {})
        if (set(values) != SCENARIOS | {'RAVEN'}
                or not all(finite_probability(v) for v in values.values())):
            raise ValueError('An assessed model result requires every finite scenario')
        score = values['RAVEN']
        # Released CandidateSet.py excludes NSFP from the limiting minimum
        # once NSFP >= .9. Keep this native convention, not a new score.
        limiting = min(1. if k == 'NSFP' and values[k] >= .9 else values[k] for k in SCENARIOS)
        if not math.isclose(score, limiting, rel_tol=1e-12, abs_tol=1e-12):
            raise ValueError('Native combined score differs from its limiting scenario')
    elif assessment.get('result') is not None:
        raise ValueError('Unresolved model assessments cannot supply a score')

    checks = vetting.get('checks', [])
    names = [c.get('test') for c in checks]
    if len(names) != len(set(names)) or not set(names) <= FLUX_CHECKS:
        raise ValueError('Duplicate or unsupported flux check')
    if any(c.get('status') not in ('clear', 'concern', 'not_evaluated', 'unavailable', 'needs_data') for c in checks):
        raise ValueError('Unknown flux check state')
    for check in checks:
        if check.get('status') == 'needs_data' and not (
                check.get('test') == 'invalid_transits' and check.get('policy') == MONITORING_POLICY
                and check.get('leo_status') == 'concern' and two_intact_transits(vetting)):
            raise ValueError('Unsupported missing-data flux check')
    concerns = sorted(c['test'] for c in checks if c['status'] == 'concern')
    complete_clear = (set(names) == FLUX_CHECKS and all(c['status'] == 'clear' for c in checks)
                      and vetting.get('status') == 'clear')
    two_event_review = (set(names) == FLUX_CHECKS and two_intact_transits(vetting)
        and all(c['status'] == ('needs_data' if c['test'] == 'invalid_transits' else 'clear')
                for c in checks))
    flux_state = ('clear' if complete_clear else 'needs_data' if two_event_review else
                  'concern' if concerns else 'unresolved')
    model_above = score is not None and score >= MODEL_THRESHOLD
    if complete_clear and model_above:
        priority, reason = 'high', 'flux_and_model_support'
    elif two_event_review:
        # TESS can trigger follow-up on two events. Preserve the native
        # incomplete event-count verdict; this never becomes a full flux pass.
        priority, reason = 'review', 'two_transits_need_more_observations'
    elif complete_clear or model_above:
        priority, reason = 'review', 'evidence_requires_review'
    elif score is not None and concerns:
        priority, reason = 'lower', 'model_below_threshold_and_flux_concern'
    else:
        priority, reason = 'unresolved', 'incomplete_or_unsupported_evidence'
    return {'policy_version': VERSION, 'priority': priority, 'reason': reason,
            'review_alert': priority in ('high', 'review'), 'retained': True,
            'validated_planet': False, 'model_state': state, 'model_score': score,
            'model_threshold': MODEL_THRESHOLD, 'flux_state': flux_state,
            'flux_concerns': concerns}
