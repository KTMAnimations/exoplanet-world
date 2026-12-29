"""Geocentric single-lens parallax using the measured BCRS observer trajectory."""

from __future__ import annotations

import math

import numpy as np
from astropy import units as u
from astropy.coordinates import get_body_barycentric_posvel
from astropy.time import Time

from .lens_fit import _errors, _optimize, _seed, summary
from .lens_physics import single_excess

_COLUMNS = ("observer_x_km", "observer_y_km", "observer_z_km")


def observer_positions(curve, index):
    """Cartesian barycentric positions in km, at the retained exposure midpoints."""
    if not all(key in curve.extras for key in _COLUMNS):
        return None
    return np.column_stack([curve.extras[key][index] for key in _COLUMNS]).astype(float)


def _reference(curve, epoch):
    """Earth supplies a tangent frame only. No Earth orbit substitutes for Roman."""
    earth, velocity = get_body_barycentric_posvel(
        "earth",
        Time(epoch, format="jd", scale="tdb"),
        ephemeris="builtin",
    )
    return {
        "epoch": epoch,
        "ra_deg": curve.source.ra_deg,
        "dec_deg": curve.source.dec_deg,
        "earth_au": earth.xyz.to_value(u.au).tolist(),
        "earth_au_day": velocity.xyz.to_value(u.au / u.day).tolist(),
        "ephemeris_types": curve.metadata.get("ephemeris_types", []),
    }


def projected_offset(time, observer_km, reference):
    """North and east projection of Earth tangent minus measured observer, in AU."""
    time = np.asarray(time, float)
    observer = np.asarray(observer_km, float)
    if observer.shape != time.shape + (3,) or not np.isfinite(observer).all():
        raise ValueError(
            "Parallax needs one finite BCRS observer vector in km per time."
        )
    observer = observer / u.au.to(u.km)
    distance = np.linalg.norm(observer, axis=-1)
    if np.any((distance < 0.5) | (distance > 1.5)):
        raise ValueError(
            "Observer coordinates are inconsistent with a near-Earth orbit."
        )
    dt = time - reference["epoch"]
    delta = reference["earth_au"] + dt[..., None] * reference["earth_au_day"] - observer
    ra, dec = np.deg2rad([reference["ra_deg"], reference["dec_deg"]])
    north = [-np.cos(ra) * np.sin(dec), -np.sin(ra) * np.sin(dec), np.cos(dec)]
    east = [-np.sin(ra), np.cos(ra), 0]
    return delta @ north, delta @ east


def parallax_excess(dt, exp, offset, params):
    """Gould convention, delta tau = pi dot ds and delta beta = pi cross ds."""
    dn, de = offset
    pn, pe = params["pi_e_north"], params["pi_e_east"]
    te = params["t_e_days"]
    shifted = dt + te * (pn * dn + pe * de)
    beta = params["u0"] + pn * de - pe * dn
    # The spacecraft displacement is constant within an exposure.
    return single_excess(
        shifted, exp, np.maximum(abs(beta), 1e-12), te, params.get("rho")
    )


def fit_parallax(curve, data, fit):
    """Fit both signs of u0. A parallax solution can be strongly degenerate."""
    m = fit.model
    if curve.time_system != "BJD_TDB" or curve.source.ra_deg is None:
        return {
            "status": "unavailable",
            "reason": "Requires BJD_TDB and ICRS coordinates.",
        }
    if data.width < 7 or len(data.t) < 30:
        return {
            "status": "insufficient_coverage",
            "reason": "Requires 30 samples over at least a week.",
        }
    try:
        observer = observer_positions(curve, data.index)
        if observer is None:
            return {
                "status": "unavailable",
                "reason": "Measured observer ephemeris is missing.",
            }
        reference = _reference(curve, m["epoch"])
        offset = projected_offset(curve.time[data.index], observer, reference)
    except (ValueError, ArithmeticError, TypeError, OverflowError):
        return {
            "status": "unavailable",
            "reason": "The supplied observer trajectory is invalid.",
        }
    start = _seed(fit)
    lower, upper = (b.copy() for b in data.bounds)
    if m["rho"] is not None:
        lower.append(math.log(1e-5))
        upper.append(math.log(50.0))
    bounds = (lower + [-5, -5], upper + [5, 5])
    modes = []
    for sign in (1, -1):

        def parameters(p):
            return {
                "epoch": data.origin + p[0],
                "u0": sign * math.exp(p[1]),
                "t_e_days": math.exp(p[2]),
                "rho": math.exp(p[3]) if len(p) == 6 else None,
                "pi_e_north": p[-2],
                "pi_e_east": p[-1],
                "pi_e": math.hypot(*p[-2:]),
            }

        def model(p):
            return parallax_excess(data.t - p[0], data.exp, offset, parameters(p))

        result = min(
            (
                _optimize(
                    lambda p: data.project(model(p)), start + list(seed), bounds, 90
                )
                for seed in ((0, 0), (0.15, -0.15), (-0.15, 0.15))
            ),
            key=lambda r: r.cost,
        )
        candidate = summary(
            data,
            m["model"] + "_parallax",
            parameters(result.x),
            model(result.x),
            k=len(result.x),
        ).model
        errors = _errors(result, candidate["dof"])
        candidate.update(
            {
                "converged": result.success,
                "at_bound": bool(np.any(result.active_mask)),
                "delta_chi2": m["chi2"] - candidate["chi2"],
                "delta_bic": m["bic"] - candidate["bic"],
                "pi_e_north_err": errors[-2] if errors is not None else None,
                "pi_e_east_err": errors[-1] if errors is not None else None,
            }
        )
        modes.append(candidate)
    best, other = sorted(modes, key=lambda row: row["chi2"])
    best["opposite_sign"] = other
    best["reference"] = reference
    best["sign_delta_chi2"] = other["chi2"] - best["chi2"]
    return best
