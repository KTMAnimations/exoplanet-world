"""Conservative impossibility bounds for development recovery scoring only.

The native joint.fit_peak parameterization has period = p0 + q[1]/cycles,
with abs(q[1]) <= duration and cycles >= 1. Therefore every fitted period
lies in [p0-duration, p0+duration], regardless of masks or input baseline.
Disjoint intervals prove a fit cannot satisfy the unchanged period endpoint.

This is not a detection filter, planet classification, or production fitting
policy. References may select work only AFTER blind search, never initialize a
fit. Published-reference audits and scientific parameter estimation still need
their own fits. Callers must pin the native fitting implementation separately.
"""
import math


def possible_period_recovery(candidate, references, relative_tolerance=.001):
    """Return True unless non-recovery is proven for every reference period.

    Missing/invalid inputs remain eligible for fitting. In particular an empty
    reference list cannot silently suppress work. Boundaries are inclusive.
    """
    if not references or not math.isfinite(relative_tolerance) or relative_tolerance < 0:
        return True
    period, hours = candidate.get('period_days'), candidate.get('duration_hours')
    if not all(isinstance(x, (int, float)) and math.isfinite(x) and x > 0 for x in (period, hours)):
        return True
    # Round outwards so floating-point boundaries cannot create a false proof.
    low = math.nextafter(period - hours / 24, -math.inf)
    high = math.nextafter(period + hours / 24, math.inf)
    for reference in references:
        target = reference.get('pl_orbper')
        if not isinstance(target, (int, float)) or not math.isfinite(target) or target <= 0:
            return True
        target_low = math.nextafter(target * (1 - relative_tolerance), -math.inf)
        target_high = math.nextafter(target * (1 + relative_tolerance), math.inf)
        if low <= target_high and high >= target_low:
            return True
    return False
