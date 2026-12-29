"""Rectilinear microlensing magnification, in angular Einstein-radius units."""

from __future__ import annotations

from functools import lru_cache
import math

import numpy as np
from scipy.optimize import brentq


@lru_cache(maxsize=16)
def quadrature(n):
    nodes, weights = np.polynomial.legendre.leggauss(n)
    return nodes / 2, weights / 2


def point_excess(u):
    """A - 1, rationalized to retain the low-amplitude wings."""
    u = np.abs(np.asarray(u, dtype=float))
    with np.errstate(divide="ignore", over="ignore"):
        den = u * np.sqrt(u * u + 4)
        return 4 / (den * (u * u + 2 + den))


def point_magnification(u):
    """Point-source single-lens magnification. A point caustic diverges at u=0."""
    return 1 + point_excess(u)


def finite_magnification(u, rho):
    """Uniform-disk, single-lens magnification, including exact alignment.

    Integrate analytically along a ray from the lens (Lee et al. 2009) and
    use Gaussian quadrature in angle. For an exterior lens the substitution
    sin(theta) = (rho/u) sin(phi) regularizes the tangent rays. Far from
    the disk, the leading disk-average correction avoids cancellation.
    """
    if not math.isfinite(rho) or rho <= 0:
        raise ValueError("rho must be a positive finite source radius.")
    sep = np.abs(np.asarray(u, dtype=float))
    if not np.isfinite(sep).all():
        raise ValueError("Lens separations must be finite.")
    radius = sep.ravel()
    out = np.empty_like(radius)
    # The next term relative to A is < 1e-9 at rho/u < 0.01.
    far = radius > 100 * rho
    x = radius[far]
    out[far] = point_magnification(x) + (
        4 * rho**2 * (x**2 + 1) / (x**3 * (x**2 + 4) ** 2.5)
    )
    nodes, weights = quadrature(40)
    theta = (nodes + 0.5) * (np.pi / 2)
    cos, sin = np.cos(theta), np.sin(theta)
    for inside, sel in ((True, radius <= rho), (False, (radius > rho) & ~far)):
        ix = np.flatnonzero(sel)
        for start in range(0, len(ix), 2048):
            rows = ix[start : start + 2048]
            x = radius[rows, None]
            if inside:
                h = np.sqrt(np.maximum(0, rho**2 - (x * sin) ** 2))
                # Pair opposite rays. Each has its near endpoint at zero.
                a, b = h + x * cos, h - x * cos
                integral = a * np.sqrt(a * a + 4) + b * np.sqrt(b * b + 4)
            else:
                cos_theta = np.sqrt(1 - ((rho / x) * sin) ** 2)
                a, b = x * cos_theta + rho * cos, x * cos_theta - rho * cos
                # F(a)-F(b), F(r)=r sqrt(r^2+4), avoiding loss of significance.
                da, db = np.sqrt(a * a + 4), np.sqrt(b * b + 4)
                integral = 2 * rho * cos * (da + b * (a + b) / (da + db))
                integral *= (rho / x) * cos / cos_theta
            out[rows] = np.sum(integral * weights, axis=1) / (2 * rho**2)
    return out.reshape(sep.shape)[()]


def single_excess(delta_days, exposure_days, u0, t_e_days, rho=None):
    """Exposure-averaged excess, preserving the narrow point-source cusp."""
    tau = np.asarray(delta_days, dtype=float) / t_e_days
    dt = np.broadcast_to(exposure_days, tau.shape) / t_e_days
    impact = np.broadcast_to(np.abs(u0), tau.shape)
    u = np.hypot(tau, impact)
    result = np.array(
        point_excess(u) if rho is None else finite_magnification(u, rho) - 1
    )
    # The midpoint error is second order in this ratio. Evaluate long
    # exposures explicitly, including source-limb crossings.
    select = dt > 0.001 * np.maximum(u, rho or 0.0)
    if not np.any(select):
        return result
    center, width = tau[select], dt[select]
    n = 5 if rho is None else 12 if np.any(width > 0.1 * rho) else 3
    nodes, weights = quadrature(n)
    x = center[:, None] + width[:, None] * nodes
    r = np.hypot(x, impact[select, None])
    if rho is None:
        values = point_excess(r)
        # Integrate the singular term analytically when an exposure spans
        # the cusp. The remainder is smooth even for very small impact.
        sharp = width > 0.25 * u[select]
        if np.any(sharp):
            lo = center[sharp] - width[sharp] / 2
            hi = center[sharp] + width[sharp] / 2
            beta = impact[select][sharp]
            exact = (np.arcsinh(hi / beta) - np.arcsinh(lo / beta)) / width[sharp]
            values[sharp] += exact[:, None] - 1 / r[sharp]
    else:
        values = finite_magnification(r, rho) - 1
    result[select] = np.sum(values * weights, axis=1)
    return result


def fwhm_days(t_e_days, u0, rho=None):
    """Width at half the excess over baseline for an instantaneous exposure."""
    if rho is None:
        half_excess = point_excess(u0) / 2
        product = math.sqrt(half_excess * (2 + half_excess))
        half_u = math.sqrt(2 / (product * (1 + half_excess + product)))
    else:
        half = 0.5 * (1 + finite_magnification(u0, rho))
        half_u = brentq(
            lambda x: finite_magnification(x, rho) - half,
            u0,
            4 * (1 + rho + u0),
        )
    return 2 * t_e_days * math.sqrt(max(0, half_u**2 - u0**2))


def binary_solver(tolerance=1e-5):
    """A fresh solver per fitting task. Avoid global mutable tolerance state."""
    from VBMicrolensing import VBMicrolensing

    engine = VBMicrolensing()
    engine.RelTol = engine.Tol = tolerance
    return engine


def binary_magnification(
    time,
    *,
    epoch,
    t_e_days,
    u0,
    s,
    q,
    alpha_rad,
    rho,
    exposure_s=0.0,
    engine=None,
    nodes=5,
):
    """Static binary lens with a uniform source, VBMicrolensing convention.

    Origin at the center of mass, secondary on the positive x axis.
    X=u0 sin(alpha)-tau cos(alpha), Y=-u0 cos(alpha)-tau sin(alpha).
    The time coordinate is translated before calling the native solver.
    """
    params = np.array([epoch, t_e_days, u0, s, q, alpha_rad, rho], dtype=float)
    time, exp = np.broadcast_arrays(
        np.asarray(time, float), np.asarray(exposure_s, float)
    )
    if (
        not np.isfinite(params).all()
        or not (0 < q <= 1 and s > 0 and rho > 0 and t_e_days > 0)
        or not np.isfinite(time).all()
        or not np.isfinite(exp).all()
        or np.any(exp < 0)
        or nodes not in {1, 3, 5, 9, 15, 25}
    ):
        raise ValueError(
            "Invalid binary lens parameters, times or integration settings."
        )
    if engine is None:
        engine = binary_solver()
    params = [
        math.log(s),
        math.log(q),
        u0,
        alpha_rad,
        math.log(rho),
        math.log(t_e_days),
        0.0,
    ]
    if not np.any(exp):
        nodes = 1
    offsets, weights = quadrature(nodes)
    grid = (time.ravel()[:, None] - epoch) + exp.ravel()[:, None] * offsets / 86400
    if not grid.size:
        return np.empty(time.shape)
    values = np.asarray(engine.BinaryLightCurve(params, grid.ravel().tolist())[0])
    if values.size != grid.size or not np.isfinite(values).all() or np.any(values <= 0):
        raise ArithmeticError("Binary lens solver returned invalid magnification.")
    return np.sum(values.reshape(grid.shape) * weights, axis=1).reshape(time.shape)[()]
