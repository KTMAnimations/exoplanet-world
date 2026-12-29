"""Check single-lens timescale ambiguity and local coverage without refitting the event."""

from __future__ import annotations

import math

import numpy as np

from .lens_fit import Data, Fit
from .lens_physics import single_excess


def _coverage(t, center, fwhm):
    """Count primary-band baseline samples separated from the peak by large gaps."""
    intervals = np.diff(t)
    threshold = max(10 * np.median(intervals), 2 * fwhm)
    gaps = intervals > threshold
    in_gap = bool(np.any(gaps & (t[:-1] < center) & (center < t[1:])))
    blocks = np.r_[0, np.cumsum(gaps)]
    distance = np.abs(t - center)
    # A rising or falling event has one observed edge block. A peak inside
    # a gap has no observed block around the time of closest approach.
    local = (blocks == blocks[np.argmin(distance)]) & (not in_gap)
    baseline = distance > 2 * fwhm
    return {
        "local_points": int(local.sum()),
        "local_baseline_points": int((local & baseline).sum()),
        "separated_baseline_points": int((~local & baseline).sum()),
        "gap_count": int(gaps.sum()),
        "gap_threshold_days": float(threshold),
        "largest_gap_days": float(intervals.max()),
        "peak_in_gap": in_gap,
        "peak_outside_observations": bool(center < t[0] or center > t[-1]),
    }


def identify_geometry(data: Data, fit: Fit, primary: str) -> dict:
    """Test two alternate geometries at fixed t0, u0*tE and rho*tE.

    Profile each band's source and baseline flux using the same ordinary
    weights, including for a robustly fitted nominal trajectory. An admissible
    alternate within one chi-square unit or better witnesses ambiguity. Failure
    to find one on this restricted path cannot establish identifiability.
    """
    m = fit.model
    center = m["offset_days"]
    low, high = data.bounds
    bounds = {"u0": (low[1], high[1]), "t_e_days": (low[2], high[2])}
    if m["rho"] is not None:
        # fit_single appends these log bounds only for finite sources.
        bounds["rho"] = (math.log(1e-5), math.log(50.0))

    def chi2(excess):
        residual = data.project(excess)
        return float(residual @ residual)

    nominal = chi2(fit.x)
    trials = {}
    for key, factor in (("shorter", 1 / 3), ("longer", 3)):
        params = {
            "t_e_days": float(m["t_e_days"] * factor),
            "u0": float(m["u0"] / factor),
            "rho": None if m["rho"] is None else float(m["rho"] / factor),
        }
        outside = [
            name
            for name, (lo, hi) in bounds.items()
            if not lo <= math.log(params[name]) <= hi
        ]
        value = None
        if not outside:
            value = chi2(single_excess(data.t - center, data.exp, **params))
        trials[key] = {
            **params,
            "admissible": not outside,
            "outside_bounds": outside,
            "chi2": value,
            "delta_chi2": None if value is None else value - nominal,
        }
    best = min(
        (row["delta_chi2"] for row in trials.values() if row["admissible"]),
        default=None,
    )
    return {
        "factor_three_degenerate": best is not None and best <= 1.0,
        "factor_three_delta_chi2": best,
        "factor_three_trials": trials,
        "nominal_chi2": nominal,
        **_coverage(data.t[data.groups[primary]], center, m["fwhm_days"]),
    }
