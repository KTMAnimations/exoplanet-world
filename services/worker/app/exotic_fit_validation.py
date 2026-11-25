"""Validate numerical boundaries without repairing or inventing measurements."""
from functools import wraps

import numpy as np


class FitSetupError(ValueError):
    """A shared prior/bound is invalid; another aperture cannot repair it."""


class CandidateFitError(ValueError):
    """This candidate has insufficient usable measurements or invalid numerics."""


MINIMUM_FIT_FRAMES = 5

# Human-readable names for the EXOTIC fit parameters surfaced in error messages.
FIT_PARAMETER_LABELS = {
    "tmid": "mid-transit time", "per": "orbital period", "rprs": "planet-to-star radius ratio",
    "ars": "scaled semi-major axis", "inc": "inclination", "ecc": "eccentricity",
    "omega": "argument of periastron",
}


def validate_frame_count(count):
    if count < MINIMUM_FIT_FRAMES:
        raise ValueError(f"EXOTIC needs at least {MINIMUM_FIT_FRAMES} retained science frames; {count} selected.")


def validate_series(times, fluxes, errors, airmasses, *, minimum=MINIMUM_FIT_FRAMES):
    arrays = [np.asarray(value) for value in (times, fluxes, errors, airmasses)]
    if any(value.ndim != 1 or value.shape != arrays[0].shape for value in arrays):
        raise CandidateFitError("Light-curve measurements and uncertainties must have matching rows.")
    if len(arrays[0]) < minimum:
        raise CandidateFitError(f"Fewer than {minimum} usable measurements remain. Review the selected stars and frame exclusions.")
    if any(not np.isfinite(value).all() for value in arrays):
        raise CandidateFitError("Nonfinite light-curve measurements remain. Review the selected stars and frame quality.")
    if any(np.any(value <= 0) for value in arrays[1:]):
        raise CandidateFitError("Flux, uncertainty and airmass must be positive. Review the measurements and frame quality.")
    if np.max(arrays[0]) <= np.min(arrays[0]):
        raise CandidateFitError("The retained measurements have no time coverage. Check the observation timestamps.")


def guarded_fitter(original):
    @wraps(original)
    def fit(time, data, dataerr, airmass, prior, bounds, *args, **kwargs):
        for name, value in prior.items():
            if not np.isscalar(value) or not np.isfinite(value):
                raise FitSetupError(f"The {name} prior is not finite. Review the planet's catalog parameters.")
        for name, values in bounds.items():
            values = np.asarray(values)
            label = FIT_PARAMETER_LABELS.get(name, name)
            if values.shape != (2,) or not np.isfinite(values).all():
                raise FitSetupError(f"The catalog {label} values are missing or invalid, so EXOTIC cannot set a fitting range. Review this planet's catalog parameters.")
            # A zero-width bound means the catalog gives no uncertainty for this
            # parameter, so EXOTIC pins it with no room to fit (e.g. a planet whose
            # NASA default row has no mid-transit-time uncertainty).
            # A reversed bound is not that. EXOTIC 4.3.1 writes the mid-transit
            # range upper-first when the frames predate the catalog's reference
            # transit, and its sampler covers the same interval either way, so
            # those values reach EXOTIC exactly as it computed them.
            if values[0] == values[1]:
                raise FitSetupError(f"The catalog has no {label} uncertainty for this planet, so EXOTIC can't set a fitting range for it. This observation can't be reduced automatically without it.")
        for name in ("per", "ars", "rprs"):
            if name in prior and prior[name] <= 0:
                raise FitSetupError(f"The {name} prior must be positive. Review the planet's catalog parameters.")
        if "ecc" in prior and not 0 <= prior["ecc"] < 1:
            raise FitSetupError("The eccentricity prior must lie between zero and one.")
        validate_series(time, data, dataerr, airmass, minimum=len(bounds)+1)
        result = original(time, data, dataerr, airmass, prior, bounds, *args, **kwargs)
        validate_series(result.time, result.data, result.dataerr, result.airmass, minimum=len(bounds)+1)
        residuals = np.asarray(result.residuals)
        if residuals.shape != np.asarray(result.time).shape or not np.isfinite(residuals).all():
            raise CandidateFitError("The fitted residuals are not finite or do not match the measurements.")
        if not np.isfinite(np.std(residuals)) or np.std(residuals) <= 0:
            raise CandidateFitError("The measurements have no measurable residual scatter for estimating uncertainties.")
        for values in (getattr(result, "parameters", {}), getattr(result, "errors", {})):
            if any(not np.isfinite(value) for value in values.values()):
                raise CandidateFitError("The fitted parameters or uncertainties are not finite.")
        return result
    return fit
