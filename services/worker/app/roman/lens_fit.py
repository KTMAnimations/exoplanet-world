"""Profiled photometry and geometry optimization for Roman microlensing."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
import math

import numpy as np
from scipy.optimize import least_squares

from .lens_physics import fwhm_days, single_excess


def robust_sigma(x):
    return 1.482602218505602 * np.median(np.abs(x - np.median(x)))


def noise_inflation(t, f, e):
    """Scatter about local linear interpolation, accounting for irregular sampling."""
    if len(t) < 24:
        return 1.0
    frac = np.diff(t)[:-1] / (t[2:] - t[:-2])
    delta = f[1:-1] - (1 - frac) * f[:-2] - frac * f[2:]
    error = np.sqrt(e[1:-1] ** 2 + ((1 - frac) * e[:-2]) ** 2 + (frac * e[2:]) ** 2)
    # Large gaps can mix unrelated seasons. A tiny sample gives no reliable scale.
    ok = (t[2:] - t[:-2]) < 10 * np.median(np.diff(t))
    return (
        max(1.0, float(robust_sigma(delta[ok] / error[ok]))) if ok.sum() >= 20 else 1.0
    )


@dataclass(frozen=True)
class Data:
    origin: float
    t: np.ndarray
    f: np.ndarray
    e: np.ndarray
    exp: np.ndarray
    band: np.ndarray
    direct: bool
    index: np.ndarray

    def subset(self, rows):
        return Data(
            self.origin,
            self.t[rows],
            self.f[rows],
            self.e[rows],
            self.exp[rows],
            self.band[rows],
            self.direct,
            self.index[rows],
        )

    @cached_property
    def groups(self):
        return {str(b): np.flatnonzero(self.band == b) for b in np.unique(self.band)}

    @cached_property
    def cadence(self):
        return min(
            np.median(np.diff(self.t[g])) for g in self.groups.values() if len(g) > 1
        )

    @cached_property
    def width(self):
        return float(np.ptp(self.t))

    @cached_property
    def weight(self):
        return self.e**-2

    @cached_property
    def null(self):
        return self.project(np.zeros_like(self.f), stats=True)

    @cached_property
    def bounds(self):
        # Allow either wing to be observed without forcing t0 into the data.
        min_te = max(1e-5, min(self.cadence / 5, np.median(self.exp)))
        return (
            [self.t.min() - self.width, math.log(1e-5), math.log(min_te)],
            [
                self.t.max() + self.width,
                math.log(8.0),
                math.log(max(500.0, 10 * self.width)),
            ],
        )

    def project(self, x, x2=None, *, weights=None, stats=False):
        """Variable projection of per-band baseline and nonnegative source fluxes.

        The intercept is free even in signed difference flux. For two sources,
        test both faces of the positive quadrant if the free solution is outside.
        """
        pred = np.empty_like(self.f)
        bands = {}
        for name, ix in self.groups.items():
            w = self.weight[ix] if weights is None else self.weight[ix] * weights[ix]
            sw = w.sum()
            y = self.f[ix]
            y0 = np.dot(w, y) / sw
            a0 = np.dot(w, x[ix]) / sw
            a = x[ix] - a0
            aa = np.dot(w, a * a)
            ay = np.dot(w, a * (y - y0))
            fs = max(0.0, ay / aa) if aa > 0 else 0.0
            fs2 = 0.0
            b0 = 0.0
            if x2 is not None:
                b0 = np.dot(w, x2[ix]) / sw
                b = x2[ix] - b0
                bb = np.dot(w, b * b)
                ab = np.dot(w, a * b)
                by = np.dot(w, b * (y - y0))
                det = aa * bb - ab * ab
                if det > 1e-12 * aa * bb and ay * bb > by * ab and by * aa > ay * ab:
                    fs, fs2 = (ay * bb - by * ab) / det, (by * aa - ay * ab) / det
                elif bb > 0 and max(0, by) ** 2 / bb > fs * ay:
                    fs, fs2 = 0.0, max(0.0, by / bb)
            baseline = y0 - fs * a0 - fs2 * b0
            pred[ix] = y0 + fs * a
            if x2 is not None:
                pred[ix] += fs2 * b
            if stats:
                bands[name] = {
                    "points": len(ix),
                    "baseline_flux": baseline,
                    "source_flux": fs,
                    "blend_flux": baseline - fs - fs2 if self.direct else None,
                    "chi2": np.sum(((y - pred[ix]) / self.e[ix]) ** 2),
                }
                if x2 is None and aa > 0:
                    # Conditional on lens geometry, with fixed photometric weights.
                    bands[name]["conditional_source_err"] = 1 / math.sqrt(aa)
                if x2 is not None:
                    bands[name]["second_source_flux"] = fs2
        residual = (self.f - pred) / self.e
        if stats:
            return residual, bands
        return residual


def prepare(curve):
    direct = curve.flux_kind == "direct" or curve.reference_flux is not None
    flux = curve.direct_flux if direct else curve.flux
    valid = curve.valid & np.isfinite(flux)
    info = {
        "input_points": len(valid),
        "invalid_or_flagged": int((~valid).sum()),
        "flux_kind": "direct" if direct else "difference",
        "reference_added": curve.flux_kind == "difference" and direct,
        "duplicate_points": 0,
        "omitted_bands": {},
        "error_scale": {},
    }
    keep = np.zeros_like(valid)
    err = curve.error.copy()
    # Simultaneous reductions of one image cannot constitute independent support.
    for b in np.unique(curve.band[valid]):
        ix = np.flatnonzero(valid & (curve.band == b))
        order = np.lexsort((err[ix], curve.time[ix]))
        ix = ix[order]
        dup = np.diff(curve.time[ix]) == 0
        info["duplicate_points"] += int(dup.sum())
        ix = ix[np.r_[True, ~dup]]
        if len(ix) < 3:
            info["omitted_bands"][str(b)] = len(ix)
            continue
        scale = noise_inflation(curve.time[ix], flux[ix], err[ix])
        info["error_scale"][str(b)] = scale
        err[ix] *= scale
        keep[ix] = True
    info["used_points"] = int(keep.sum())
    if not keep.any():
        return None, info
    t = curve.time[keep]
    data = Data(
        float(t[0]),
        t - t[0],
        flux[keep],
        err[keep],
        curve.exposure_s[keep] / 86400,
        curve.band[keep],
        direct,
        np.flatnonzero(keep),
    )
    return data, info


@dataclass
class Fit:
    model: dict
    residual: np.ndarray
    x: np.ndarray


def summary(data, name, params, x, *, k, x2=None, weights=None):
    residual, bands = data.project(x, x2, stats=True, weights=weights)
    chi2 = np.dot(residual, residual)
    k += (2 + int(x2 is not None)) * len(bands)
    dof = len(x) - k
    return Fit(
        {
            "model": name,
            "status": "fitted",
            **params,
            "bands": bands,
            "chi2": chi2,
            "dof": dof,
            "reduced_chi2": chi2 / dof if dof > 0 else None,
            "bic": chi2 + k * np.log(len(x)),
        },
        residual,
        x,
    )


def _errors(result, dof):
    """Local profile covariance in nonlinear coordinates. Reject poor rank."""
    if not result.success or dof <= 0 or np.any(result.active_mask):
        return None
    try:
        _, singular, vt = np.linalg.svd(result.jac, full_matrices=False)
    except np.linalg.LinAlgError:
        return None
    if singular[-1] < 1e-10 * max(singular[0], 1):
        return None
    scale = max(1.0, 2 * result.cost / dof)
    return np.sqrt(np.sum((vt.T / singular) ** 2, axis=1) * scale)


def _single_values(data, p):
    return single_excess(
        data.t - p[0],
        data.exp,
        math.exp(p[1]),
        math.exp(p[2]),
        math.exp(p[3]) if len(p) > 3 else None,
    )


def _optimize(fun, start, bounds, budget):
    return least_squares(
        fun,
        np.clip(start, *bounds),
        bounds=bounds,
        max_nfev=budget,
        x_scale="jac",
        xtol=1e-8,
        ftol=1e-8,
    )


def _seed(fit):
    m = fit.model
    p = [m["offset_days"], math.log(m["u0"]), math.log(m["t_e_days"])]
    if m.get("rho") is not None:
        p.append(math.log(m["rho"]))
    return p


def fit_single(data, seeds, *, weights=None, budget=65):
    finite = len(seeds[0]) == 4
    bounds = tuple(row.copy() for row in data.bounds)
    if finite:
        bounds[0].append(math.log(1e-5))
        bounds[1].append(math.log(50.0))
    root = 1 if weights is None else np.sqrt(weights)

    def objective(p):
        return root * data.project(_single_values(data, p), weights=weights)

    best = min(
        (_optimize(objective, p, bounds, budget) for p in seeds), key=lambda r: r.cost
    )
    t0, u, te = best.x[:3]
    u0, te = math.exp(u), math.exp(te)
    rho = math.exp(best.x[3]) if finite else None
    # A terminated optimizer may stop numerically close to a search bound
    # without marking it active. Do not quote a symmetric error there.
    margin = np.minimum(best.x - bounds[0], bounds[1] - best.x)
    at_bound = bool(np.any(best.active_mask) or np.any(margin[1:] < 1e-3))
    params = {
        "epoch": t0 + data.origin,
        "offset_days": t0,
        "u0": u0,
        "t_e_days": te,
        "rho": rho,
        "fwhm_days": fwhm_days(te, u0, rho),
        "t_eff_days": u0 * te,
        "source_crossing_days": rho * te if rho is not None else None,
        "converged": best.success,
        "at_bound": at_bound,
        "robust_weights": weights is not None,
    }
    fit = summary(
        data,
        "FSPL" if finite else "PSPL",
        params,
        _single_values(data, best.x),
        k=len(best.x),
        weights=weights,
    )
    err = None if at_bound else _errors(best, fit.model["dof"])
    fit.model.update(
        {
            "epoch_err_days": err[0] if err is not None else None,
            "u0_err": err[1] * u0 if err is not None else None,
            "t_e_err_days": err[2] * te if err is not None else None,
            "rho_err": err[3] * rho if finite and err is not None else None,
        }
    )
    return fit


def fit_point(data, epoch, width, *, u0=None, t_e_days=None, deep=False, weights=None):
    """Multi-start search in effective event width to limit blend degeneracy."""
    starts = []
    for impact in (0.08, 0.4, 1.2) if deep else (0.18, 0.8):
        t_scale = width / fwhm_days(1, impact)
        starts.append([epoch, math.log(impact), math.log(t_scale)])
    if u0 or t_e_days:
        impact = u0 or 0.5
        starts.insert(
            0,
            [
                epoch,
                math.log(impact),
                math.log(t_e_days or width / fwhm_days(1, impact)),
            ],
        )
    return fit_single(data, starts, weights=weights, budget=120 if deep else 60)


def robust_refit(data, fit):
    """Iteratively downweight large residuals without removing them from evidence."""
    original = fit
    for _ in range(3):
        if np.max(np.abs(fit.residual)) < 4:
            break
        scale = max(1.0, robust_sigma(fit.residual))
        weights = (
            np.minimum(1.0, 3 * scale / np.maximum(1e-10, np.abs(fit.residual))) ** 2
        )
        new = fit_single(data, [_seed(fit)], weights=weights, budget=50)
        if np.sum(np.minimum(new.residual**2, 16)) >= np.sum(
            np.minimum(fit.residual**2, 16)
        ):
            break
        fit = new
    return fit if fit.model["converged"] else original


def fit_finite(data, point, deep):
    m = point.model
    t0, width = m["offset_days"], m["fwhm_days"]
    # An interior crossing has a sharp limb and a flat top. Include seeds on
    # both sides of the limb and preserve the fitted effective event width.
    seeds = []
    for u, rho in (
        [(m["u0"], 0.6 * m["u0"]), (0.05, 0.2), (0.5, 1.0), (1.0, 3.0)]
        if deep
        else [(m["u0"], 0.6 * m["u0"]), (0.2, 0.7)]
    ):
        te = width / fwhm_days(1, u, rho)
        seeds.append([t0, math.log(u), math.log(te), math.log(rho)])
    return fit_single(data, seeds, budget=110 if deep else 45)


def fit_two_sources(data, single, anomaly):
    """Static binary source (1L2S), common tE, independent positive fluxes."""
    start = _seed(single)[:3]
    epoch2 = anomaly["epoch"] - data.origin
    width = anomaly["duration_hours"] / 24
    u2 = np.clip(width / (3 * math.exp(start[2])), 1e-4, 3)
    bounds = tuple(row + row[:2] for row in data.bounds)

    def values(p):
        return _single_values(data, p[:3]), _single_values(data, [p[3], p[4], p[2]])

    def objective(p):
        return data.project(*values(p))

    best = min(
        (
            _optimize(objective, start + [epoch2, math.log(impact)], bounds, 120)
            for impact in (u2, min(1.0, u2 * 5))
        ),
        key=lambda r: r.cost,
    )
    p = best.x
    params = {
        "epoch": p[0] + data.origin,
        "u0": math.exp(p[1]),
        "t_e_days": math.exp(p[2]),
        "epoch_2": p[3] + data.origin,
        "u0_2": math.exp(p[4]),
        "converged": best.success,
        "at_bound": bool(np.any(best.active_mask)),
    }
    x, y = values(p)
    return summary(data, "1L2S", params, x, x2=y, k=5)


def fit_flare(data, single, trigger):
    """A fast exponential rise and slower exponential decay as a contaminant test."""
    m = single.model
    w = m["fwhm_days"]
    bounds = (
        [data.t.min(), math.log(max(data.cadence / 20, 1e-7)), 0],
        [data.t.max(), math.log(data.width * 2), math.log(500.0)],
    )

    def template(p):
        dt = data.t - p[0]
        return np.exp(
            -np.abs(dt) / np.where(dt < 0, math.exp(p[1]), math.exp(p[1] + p[2]))
        )

    def objective(p):
        return data.project(template(p))

    best = min(
        (
            _optimize(objective, guess, bounds, 60)
            for guess in (
                [m["offset_days"], math.log(w / 2), 0.1],
                [trigger, math.log(w / 10), math.log(10.0)],
            )
        ),
        key=lambda r: r.cost,
    )
    p = best.x
    params = {
        "epoch": data.origin + p[0],
        "rise_days": math.exp(p[1]),
        "decay_days": math.exp(p[1] + p[2]),
        "converged": best.success,
    }
    return summary(data, "flare", params, template(p), k=3)


def fit_gaussian(data, single, *, dip=None):
    """Smooth pulse or trough as a control for an incompletely sampled wing."""
    m = single.model
    sign = -1.0 if dip is not None else 1.0
    extension = 0 if dip is not None else data.width
    bounds = (
        [data.t.min() - extension, math.log(max(1e-6, data.cadence / 10))],
        [data.t.max() + extension, math.log(data.width * 5)],
    )

    def template(p):
        return sign * np.exp(-0.5 * ((data.t - p[0]) / math.exp(p[1])) ** 2)

    def objective(p):
        return data.project(template(p))

    factor = math.sqrt(8 * math.log(2))
    if dip is None:
        start = [m["offset_days"], math.log(m["fwhm_days"] / factor)]
    else:
        start = [dip["epoch"], math.log(dip["duration_hours"] / (24 * factor))]
    best = _optimize(objective, start, bounds, 50)
    if dip is not None:
        # A narrow negative trigger can be just one visit near a broad trough.
        broad = _optimize(
            objective, [dip["peak_epoch"], math.log(data.width / 5)], bounds, 50
        )
        if broad.cost < best.cost:
            best = broad
    p = best.x
    params = {
        "epoch": p[0] + data.origin,
        "sigma_days": math.exp(p[1]),
        "converged": best.success,
    }
    name = "dimming" if dip is not None else "gaussian"
    return summary(data, name, params, template(p), k=2)
