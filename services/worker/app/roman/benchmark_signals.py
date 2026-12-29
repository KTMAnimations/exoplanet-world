"""Deterministic, exposure-integrated injections for the Roman search benchmark.

Truth never travels in the inputs to the search. A second draw with the same
seed and index is reproducible regardless of any previous fit or trial.
"""

from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
from typing import Literal

import numpy as np

from .models import LightCurve, Source

SCENARIOS = (
    "transit",
    "microlensing",
    "noise",
    "eclipsing_binary",
    "transit_diluted",
    "binary_dip",
    "correlated_noise",
    "transit_shallow",
    "binary_bump",
    "flare",
    "short_lens",
    "transit_sparse",
)
STRESS_SCENARIOS = (
    "faint_lens",
    "faint_short_lens",
    "faint_binary_dip",
    "faint_binary_bump",
    "lens_rising",
    "lens_falling",
    "periodic_variable",
    "isolated_outliers",
)
SUPPORTED_SCENARIOS = SCENARIOS + STRESS_SCENARIOS
CONTROLS = ("noise", "correlated_noise")
BINARY_LENSES = ("binary_dip", "binary_bump")
# Static binary lenses. Coordinates follow the VBMicrolensing convention.
# These two geometries were chosen for opposite-sign, resolved perturbations.
_TRAJECTORIES = {
    "binary_dip": (0.80, 0.0002, 0.22, 3.652),
    "binary_bump": (1.25, 0.0005, 0.20, 0.3526),
}


def synthetic_background(
    scenario: str, *, seed: int, index: int, days: float
) -> LightCurve:
    """A stylized observing window with missing and quality-flagged samples."""
    rng = np.random.default_rng([seed, index, 0])
    step = 12.1 / 1440
    time = np.arange(0, days, step)
    band = np.full(len(time), "F146")
    # Approximate the interrupted primary-band cadence with alternating color visits.
    visits = np.rint(np.arange(0.125, days, 0.125) / step).astype(int)
    visits = visits[visits < len(time)]
    band[visits[::2]] = "F087"
    band[visits[1::2]] = "F213"
    keep = (rng.random(len(time)) > 0.025) & (
        np.abs(time - rng.uniform(0.1, 0.9) * days) > min(0.07, days / 40)
    )
    time, band = time[keep], band[keep]
    quality = rng.random(len(time)) < 0.018
    baseline = np.select([band == "F087", band == "F213"], [0.64, 0.81], 1.0)
    sigma = rng.uniform(0.0017, 0.0030)
    err = sigma * np.sqrt(baseline) * rng.uniform(0.85, 1.15, len(time))
    flux = baseline + err * rng.normal(size=len(time))
    if scenario != "noise":
        # Stationary Ornstein-Uhlenbeck process, with exact transitions over gaps.
        ar = np.exp(-np.diff(time) / 0.08)
        red = rng.normal(size=len(time))
        for j, a in enumerate(ar):
            red[j + 1] = a * red[j] + np.sqrt(1 - a * a) * red[j + 1]
        strength = 1.35 if scenario == "correlated_noise" else 0.32
        slow = np.sin(2 * np.pi * time / rng.uniform(2, 7) + rng.uniform(0, 2 * np.pi))
        flux += baseline * sigma * strength * (red + 0.9 * slow)
    flux[quality] += rng.normal(0, 0.09, quality.sum())
    return LightCurve(
        source=Source(
            f"synthetic-{seed}-{index:05d}",
            metadata={"synthetic": True, "radius_solar": 1.0, "mass_solar": 1.0},
        ),
        time=2461448.5 + time,
        flux=flux,
        error=err,
        quality=quality,
        exposure_s=np.full(len(time), 66.0),
        band=band,
        time_system="BJD_TDB",
        metadata={"synthetic": True, "data_kind": "synthetic"},
        exposure_id=np.array([f"sim-{index}-{j}" for j in range(len(time))]),
    )


def _block_shuffle(curve: LightCurve, rng: np.random.Generator) -> np.ndarray:
    """Shuffle blocks *within* each passband, retaining local residual ordering."""
    result = curve.flux.copy()
    direct = curve.direct_flux if curve.reference_flux is not None else curve.flux
    valid = curve.valid & np.isfinite(direct)
    for band in np.unique(curve.band[valid]):
        use = valid & (curve.band == band)
        y = direct[use]
        err = curve.error[use]
        level = np.median(y)
        residual = (y - level) / err
        n = min(16, max(1, len(y) // 4))
        blocks = [residual[i : i + n] for i in range(0, len(y), n)]
        shuffled = np.concatenate([blocks[i] for i in rng.permutation(len(blocks))])
        result[use] += (level + err * shuffled) - y
    return result


def _stellar_properties(source: Source) -> tuple[float, float, str]:
    try:
        mass = float(source.metadata.get("mass_solar"))
        radius = float(source.metadata.get("radius_solar"))
    except (ValueError, TypeError, OverflowError):
        pass
    else:
        if np.isfinite([mass, radius]).all() and min(mass, radius) > 0:
            return mass, radius, "supplied"
    return 1.0, 1.0, "solar_assumption"


def _altered_curve(curve, flux):
    # Independent extraction channels have not seen this simulated event.
    # Preserve position, quality and calibration evidence for systematics checks.
    auxiliary = {
        "aperture_flux",
        "aperture_error",
        "raw_flux",
        "raw_error",
        "difference_flux",
    }
    extras = {k: v for k, v in curve.extras.items() if k not in auxiliary}
    return replace(curve, flux=flux, extras=extras)


def _eclipse(time, start, source, scenario, rng):
    """Return fractional changes before blending and the *primary* ephemeris."""
    import batman

    binary = scenario == "eclipsing_binary"
    p = batman.TransitParams()
    p.per = (
        rng.uniform(6.4, 9.8) if scenario == "transit_sparse" else rng.uniform(1.6, 3.4)
    )
    p.t0 = start + rng.uniform(0, p.per)
    p.rp = {
        "transit_shallow": rng.uniform(0.020, 0.040),
        "transit_diluted": 0.115,
        "eclipsing_binary": 0.45,
    }.get(scenario, rng.uniform(0.084, 0.125))
    mass, radius, stellar_model = _stellar_properties(source)
    # Kepler's third law, solar units and days. EB includes a secondary mass.
    total_mass = mass * (1.45 if binary else 1.0)
    p.a = 4.2083 * (total_mass * p.per**2) ** (1 / 3) / radius
    if not np.isfinite(p.a) or p.a <= 1 + p.rp:
        raise ValueError("The simulated orbit intersects the inferred stellar surface.")
    b = rng.uniform(0.06, 0.74)
    p.inc = np.degrees(np.arccos(b / p.a))
    p.ecc, p.w = 0.0, 90.0
    p.limb_dark, p.u = "quadratic", [0.35, 0.17]
    duration = (
        p.per / np.pi * np.arcsin(np.sqrt(((1 + p.rp) ** 2 - b**2) / (p.a**2 - b**2)))
    )
    # Evaluate exact mid-event depth separately from the sampled data.
    grid = np.append(time, p.t0)
    primary = batman.TransitModel(p, grid).light_curve(p)
    if binary:
        p.fp, p.t_secondary = 0.13, p.t0 + p.per / 2
        secondary = batman.TransitModel(p, grid, transittype="secondary").light_curve(p)
        primary = (primary + secondary - 1) / (1 + p.fp)
    fraction = {"transit_diluted": 0.20, "eclipsing_binary": 0.06}.get(scenario, 1.0)
    truth = {
        "family": "impostor" if binary else "transit",
        "epoch": p.t0,
        "period_days": p.per,
        "duration_hours": duration * 24,
        "depth": (1 - primary[-1]) * fraction,
        "radius_ratio": p.rp,
        "a_over_rstar": p.a,
        "impact_parameter": b,
        "mass_solar": mass,
        "radius_solar": radius,
        "stellar_model": stellar_model,
        "source_fraction": fraction,
    }
    if binary:
        truth.update(secondary_flux_ratio=p.fp, secondary_epoch=p.t_secondary)
    return (primary[:-1] - 1) * fraction, truth


def _point(tau, u0):
    u2 = tau * tau + u0 * u0
    return (u2 + 2) / np.sqrt(u2 * (u2 + 4))


def _binary_magnification(tau, scenario):
    from VBMicrolensing import VBMicrolensing

    s, q, u0, alpha = _TRAJECTORIES[scenario]
    rho = 0.002
    engine = VBMicrolensing()
    engine.RelTol = engine.Tol = 2e-5
    params = [np.log(s), np.log(q), u0, alpha, np.log(rho), 0.0, 0.0]

    values = np.asarray(engine.BinaryLightCurve(params, tau.tolist())[0])
    if (
        values.shape != tau.shape
        or not np.isfinite(values).all()
        or np.any(values <= 0)
    ):
        raise ArithmeticError("Invalid binary lens injection.")
    geometry = {"s": s, "q": q, "u0": u0, "alpha_rad": alpha, "rho": rho}
    # The native solver can differ by one floating-point unit between calls.
    # Quantize well below its 2e-5 tolerance for reproducible measurement hashes.
    return np.round(values, decimals=8), geometry


@lru_cache(maxsize=len(_TRAJECTORIES))
def _feature(scenario):
    # The truth window comes from the noiseless trajectory, even during outages.
    dense = np.linspace(-0.85, 0.4, 5001)
    magnification, geometry = _binary_magnification(dense, scenario)
    perturbation = magnification - _point(dense, geometry["u0"])
    peak = int(np.argmax(np.abs(perturbation)))
    profile = perturbation / perturbation[peak]
    left = np.flatnonzero(profile[:peak] < 0.5)[-1]
    right = peak + np.flatnonzero(profile[peak:] < 0.5)[0]
    return {
        "tau": dense[peak],
        "width_tau": dense[right] - dense[left],
        "sign": "positive" if perturbation[peak] > 0 else "negative",
        "delta_magnification": perturbation[peak],
    }


def _lens(time, epoch, scenario, rng):
    faint = scenario.startswith("faint_")
    scenario = scenario.removeprefix("faint_")
    fast = scenario == "short_lens"
    t_e = rng.uniform(0.06, 0.12) if fast else rng.uniform(1.7, 2.7)
    tau = (time - epoch) / t_e
    truth = {"family": "lens", "epoch": epoch, "t_e_days": t_e}
    if scenario in BINARY_LENSES:
        mag, geometry = _binary_magnification(tau, scenario)
        feature = _feature(scenario)
        truth.update(geometry)
        u0 = geometry["u0"]
        truth["anomaly"] = {
            **feature,
            "epoch": epoch + feature["tau"] * t_e,
            "duration_hours": feature["width_tau"] * t_e * 24,
        }
    else:
        u0 = rng.uniform(0.28, 0.62)
        mag = _point(tau, u0)
        truth["u0"] = u0
    half = (1 + _point(0.0, u0)) / 2
    u_half_sq = 2 * (half / np.sqrt(half * half - 1) - 1)
    truth["duration_hours"] = 2 * t_e * np.sqrt(u_half_sq - u0 * u0) * 24
    truth["source_fraction"] = 0.55
    if faint:
        # Log-uniform source dilution, fixed independently of observed errors.
        lo, hi = (
            (0.006, 0.035)
            if scenario in BINARY_LENSES
            else (0.003, 0.018)
            if fast
            else (0.001, 0.005)
        )
        truth["source_fraction"] = np.exp(rng.uniform(np.log(lo), np.log(hi)))
    return (mag - 1) * truth["source_fraction"], truth


def inject(
    curve: LightCurve,
    scenario: str,
    *,
    seed: int,
    index: int,
    background: Literal["synthetic", "supplied"] = "supplied",
) -> tuple[LightCurve, dict]:
    """Add a signal in native units. Never scale the residuals by the signal."""
    if scenario not in SUPPORTED_SCENARIOS:
        raise ValueError(f"Unknown trial scenario {scenario!r}.")
    valid = curve.valid
    if curve.flux_kind == "difference" and curve.reference_flux is not None:
        valid &= np.isfinite(curve.reference_flux)
    if not np.any(valid):
        raise ValueError("No usable observations.")
    rng = np.random.default_rng([seed, index, 1])
    if scenario in CONTROLS:
        shuffle = scenario == "correlated_noise" and background == "supplied"
        if shuffle:
            curve = _altered_curve(curve, _block_shuffle(curve, rng))
        return curve, {"family": "control", "block_shuffle": shuffle}
    direct = curve.direct_flux[valid]
    bands = curve.band[valid]
    baseline = np.empty_like(direct)
    for band in np.unique(bands):
        use = bands == band
        level = np.median(direct[use])
        if not np.isfinite(level) or level <= 0:
            raise ValueError(f"No positive, finite direct baseline for {band}.")
        baseline[use] = level
    times = curve.time[valid]
    start, stop = curve.time[0], curve.time[-1]
    # Five-node Gauss-Legendre quadrature across each actual exposure.
    nodes, weights = np.polynomial.legendre.leggauss(5)
    subtime = (times[:, None] + curve.exposure_s[valid, None] * nodes / 172800).ravel()
    chromatic = np.ones_like(direct)
    if scenario.startswith("transit") or scenario == "eclipsing_binary":
        delta, truth = _eclipse(subtime, start, curve.source, scenario, rng)
        if scenario == "eclipsing_binary":
            chromatic = np.select([bands == "F087", bands == "F213"], [0.55, 1.4], 1.0)
    else:
        epoch = start + (stop - start) * rng.uniform(0.42, 0.58)
        if scenario == "periodic_variable":
            period = rng.uniform(0.6, 3.0)
            phase = 2 * np.pi * (subtime - epoch) / period
            delta = 0.015 * (np.sin(phase) + 0.3 * np.sin(2 * phase + 0.4))
            chromatic = np.select([bands == "F087", bands == "F213"], [1.4, 0.85], 1.0)
            truth = {"family": "impostor", "epoch": epoch, "period_days": period}
        elif scenario == "isolated_outliers":
            if len(times) < 2:
                raise ValueError(
                    "Outlier test requires at least two valid measurements."
                )
            a, b = len(times) // 3, 2 * len(times) // 3
            delta = np.zeros_like(subtime)
            delta.reshape(-1, len(nodes))[[a, b]] = np.array([0.08, -0.08])[:, None]
            truth = {
                "family": "impostor",
                "positive_epoch": times[a],
                "negative_epoch": times[b],
            }
        elif scenario == "flare":
            dt = subtime - epoch
            delta = 0.08 * np.exp(-np.abs(dt) / np.where(dt < 0, 0.01, 0.09))
            chromatic = np.select([bands == "F087", bands == "F213"], [3.0, 0.4], 1.0)
            truth = {
                "family": "impostor",
                "epoch": epoch,
                "duration_hours": 2.4 * np.log(2),
            }
        else:
            if scenario == "lens_rising":
                epoch = stop + rng.uniform(0.02, 0.22)
            elif scenario == "lens_falling":
                epoch = start - rng.uniform(0.02, 0.22)
            delta, truth = _lens(subtime, epoch, scenario, rng)
            chromatic = np.select([bands == "F087", bands == "F213"], [0.78, 1.13], 1.0)
    integrated = np.sum(delta.reshape(-1, len(nodes)) * (weights / 2), axis=1)
    change = integrated * chromatic * baseline
    flux = curve.flux.copy()
    flux[valid] += change
    if not np.isfinite(flux[valid]).all():
        raise ArithmeticError("Injected curve contains nonfinite measurements.")
    errors = curve.error[valid]
    truth["ideal_white_snr"] = np.linalg.norm(change / errors)
    # A long event can be nearly constant within a short observed window.
    # Project a free constant out of each band before estimating its visibility.
    variable = change.copy()
    for band in np.unique(bands):
        use = bands == band
        weights = (np.min(errors[use]) / errors[use]) ** 2
        variable[use] -= np.average(change[use], weights=weights)
    truth["centered_white_snr"] = np.linalg.norm(variable / errors)
    return _altered_curve(curve, flux), truth
