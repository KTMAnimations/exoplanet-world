"""Roman time-domain microlensing search and targeted model comparisons.

Search a LightCurve with search_lensing. Use fit_lens on shortlisted curves to
pay for more expensive model comparisons. A fit is a hypothesis for review.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from .lens_fit import (
    fit_finite,
    fit_flare,
    fit_gaussian,
    fit_point,
    fit_two_sources,
    prepare,
    robust_refit,
)
from .lens_identifiability import identify_geometry
from .lens_physics import (
    binary_magnification,
    finite_magnification,
    point_magnification,
    single_excess,
)
from .lens_search import (
    achromaticity,
    controls,
    event_noise_scale,
    find_anomalies,
    photometry_checks,
    triggers,
    visit_evidence,
)
from .models import LightCurve, json_safe


__all__ = [
    "LensConfig",
    "lensing_series",
    "search_lensing",
    "fit_lens",
    "model_flux",
    "point_magnification",
    "finite_magnification",
    "binary_magnification",
]


@dataclass(frozen=True)
class LensConfig:
    min_points: int = 12
    min_snr: float = 8.0
    min_delta_chi2: float = 100.0
    min_anomaly_snr: float = 5.0
    min_event_points: int = 3
    max_anomalies: int = 6
    short_event_days: float = 2.0
    binary_starts: int = 4
    binary_max_nfev: int = 60
    binary_grid_points: int = 128
    binary_refine_points: int = 800

    def __post_init__(self):
        for name in (
            "min_snr",
            "min_delta_chi2",
            "min_anomaly_snr",
            "short_event_days",
        ):
            v = getattr(self, name)
            if not math.isfinite(v) or v <= 0:
                raise ValueError(f"{name} must be positive and finite.")
        limits = {
            "min_points": (8, 10**8),
            "min_event_points": (3, self.min_points // 2),
            "max_anomalies": (1, 100),
            "binary_starts": (2, 30),
            "binary_max_nfev": (5, 1000),
            "binary_grid_points": (32, 4096),
            "binary_refine_points": (0, 100000),
        }
        for name, (low, high) in limits.items():
            v = getattr(self, name)
            if type(v) is not int or not low <= v <= high:
                raise ValueError(f"{name} must be an integer between {low} and {high}.")


def search_lensing(curve: LightCurve, *, config: LensConfig | None = None) -> dict:
    """Screen for a single dominant brightening and localized signed anomalies."""
    return _search(curve, config or LensConfig(), deep=False, binary=False)


def fit_lens(
    curve: LightCurve,
    *,
    epoch=None,
    t_e_days=None,
    u0=None,
    anomaly_epoch=None,
    binary=True,
    config: LensConfig | None = None,
) -> dict:
    """Compare finite, two-source, flare and optional static binary-lens fits.

    Optional absolute epochs use the LightCurve time standard. Seeds are initial
    guesses. A supplied anomaly_epoch selects the region for the binary search.
    """
    for x in (epoch, t_e_days, u0, anomaly_epoch):
        if x is not None and not math.isfinite(x):
            raise ValueError("Initial lens parameters must be finite.")
    if (t_e_days is not None and t_e_days <= 0) or (u0 is not None and u0 <= 0):
        raise ValueError("The Einstein time and impact parameter must be positive.")
    return _search(
        curve,
        config or LensConfig(),
        deep=True,
        binary=binary,
        epoch=epoch,
        t_e_days=t_e_days,
        u0=u0,
        anomaly_epoch=anomaly_epoch,
    )


def model_flux(signal, time, band, exposure_s=0.0, *, model="single", observer_km=None):
    """Replay a serialized fit. Parallax requires BCRS observer positions in km."""
    if model == "single":
        params = signal.get("single_lens")
    elif model == "binary":
        params = signal.get("binary_lens", {}).get("best")
    elif model in (
        "two_source",
        "flare",
        "gaussian",
        "dimming",
        "point_source",
        "finite_source",
        "parallax",
    ):
        params = signal.get("alternatives", {}).get(model)
    else:
        raise ValueError("Unknown microlensing model.")
    if not params or params.get("status") != "fitted":
        raise ValueError(f"No fitted {model} model is available.")
    time, band, exp = np.broadcast_arrays(
        np.asarray(time, dtype=float),
        np.asarray(band, dtype=str),
        np.asarray(exposure_s, dtype=float),
    )
    if not np.isfinite(time).all() or not np.isfinite(exp).all() or np.any(exp < 0):
        raise ValueError(
            "Replay requires finite epochs and nonnegative exposure durations."
        )
    dt = time - params["epoch"]
    if model == "binary":
        x = (
            binary_magnification(
                time,
                exposure_s=exp,
                **{
                    k: params[k]
                    for k in ("epoch", "t_e_days", "u0", "s", "q", "alpha_rad", "rho")
                },
                nodes=params.get("integration_nodes", 5),
            )
            - 1
        )
    elif model == "parallax":
        from .lens_parallax import parallax_excess, projected_offset

        offset = projected_offset(time, observer_km, params["reference"])
        x = parallax_excess(dt, exp / 86400, offset, params)
    elif model in ("gaussian", "dimming"):
        sign = -1 if model == "dimming" else 1
        x = sign * np.exp(-0.5 * (dt / params["sigma_days"]) ** 2)
    elif model == "flare":
        x = np.exp(
            -np.abs(dt) / np.where(dt < 0, params["rise_days"], params["decay_days"])
        )
    else:
        x = single_excess(
            dt, exp / 86400, params["u0"], params["t_e_days"], params.get("rho")
        )
    if model == "two_source":
        x2 = single_excess(
            time - params["epoch_2"], exp / 86400, params["u0_2"], params["t_e_days"]
        )
    out = np.full(time.shape, np.nan)
    # Excluded filters have no measured baseline. Preserve their placement as NaN.
    for name, row in params["bands"].items():
        match = band == name
        out[match] = row["baseline_flux"] + row["source_flux"] * x[match]
        if model == "two_source":
            out[match] += row["second_source_flux"] * x2[match]
    return out


def lensing_series(curve: LightCurve, signal: dict):
    """Return the retained flux, errors and replayed models in the fitted units."""
    data, info = prepare(curve)
    if (
        data is None
        or signal["flux_kind"] != info["flux_kind"]
        or signal["time_system"] != curve.time_system
        or signal["source_id"] != curve.source_id
    ):
        raise ValueError("The curve and fitted signal are incompatible.")
    t = curve.time[data.index]
    exp = curve.exposure_s[data.index]
    series = {
        "index": data.index,
        "time": t,
        "flux": data.f,
        "error": data.e,
        "band": data.band,
        "exposure_s": exp,
        "model": model_flux(signal, t, data.band, exp),
    }
    if signal.get("binary_lens", {}).get("status") == "fitted":
        series["binary"] = model_flux(signal, t, data.band, exp, model="binary")
    if signal.get("alternatives", {}).get("parallax", {}).get("status") == "fitted":
        from .lens_parallax import observer_positions

        series["parallax"] = model_flux(
            signal,
            t,
            data.band,
            exp,
            model="parallax",
            observer_km=observer_positions(curve, data.index),
        )
    return series


def _coverage(data, fit, primary):
    m = fit.model
    width = m["fwhm_days"]
    dt = data.t[data.groups[primary]] - m["offset_days"]
    near = np.abs(dt) <= 0.5 * width
    if dt.max() <= 0.05 * width:
        stage = "rising"
    elif dt.min() >= -0.05 * width:
        stage = "falling"
    elif np.any(near) and dt.min() < -width / 2 and dt.max() > width / 2:
        stage = "peaked"
    else:
        stage = "partial"
    return stage, int(near.sum()), int((np.abs(dt) > 2 * width).sum())


def _vetting(
    data, fit, primary, alternatives, reference, stage, points, baseline_points
):
    """Separate evidence for variability from evidence specific to lensing."""
    ix = data.groups[primary]
    m = fit.model
    span = np.ptp(data.t[ix])
    relative = fit.x[ix] / np.max(fit.x[ix])
    all_elevated = np.mean(relative > 0.1) >= 0.95
    geometry = identify_geometry(data, fit, primary)
    weak = (
        m["at_bound"]
        or not m["converged"]
        or m["t_e_err_days"] is None
        or m["t_e_err_days"] > 0.5 * m["t_e_days"]
        or geometry["factor_three_degenerate"]
    )
    competing = min(
        ("linear", "quadratic", "flare", "gaussian", "dimming"),
        key=lambda key: alternatives[key].get("bic", math.inf),
    )
    delta = alternatives[competing]["bic"] - reference["bic"]
    quadratic = alternatives["quadratic"]
    dimming = alternatives["dimming"]
    dim_epoch = dimming.get("epoch", -math.inf) - data.origin
    competitive_trough = (
        "trough_epoch" in quadratic and quadratic["bic"] - reference["bic"] < 10
    ) or (
        data.t[ix[2]] < dim_epoch < data.t[ix[-3]]
        and dimming["bic"] - reference["bic"] < 10
    )
    negative_baseline = data.direct and m["bands"][primary]["baseline_flux"] <= 0
    # A distant observing block can supply every nominal baseline point.
    # Beating an even worse smooth model does not rescue a poorly fitting
    # lens with a flat timescale direction or no independent local baseline.
    poorly_identified = (
        weak
        and (m["reduced_chi2"] or 0) > 3
        and (
            geometry["factor_three_degenerate"] or geometry["local_baseline_points"] < 6
        )
    )
    unresolved = (
        negative_baseline
        or (weak and all_elevated)
        or poorly_identified
        or (delta < 10 and (weak or stage != "peaked" or baseline_points < 6))
    )
    return {
        "status": "unresolved_variability"
        if unresolved
        else "partial"
        if stage != "peaked"
        else "candidate",
        "observed_hours": 24 * span,
        "span_over_fwhm": span / m["fwhm_days"],
        "points_in_fwhm": points,
        "points_beyond_two_fwhm": baseline_points,
        "all_elevated": all_elevated,
        "nonpositive_direct_baseline": negative_baseline,
        "weak_geometry": weak,
        "geometry_test": geometry,
        "poor_fit_with_weak_geometry": poorly_identified,
        "best_smooth_control": competing,
        "competitive_trough": competitive_trough,
        "delta_bic_vs_smooth_control": delta,
    }


def _candidate_flags(
    data, info, fit, primary, stage, points, baseline_points, chromatic, short, vetting
):
    m = fit.model
    flags = []
    if stage != "peaked":
        flags.append(
            "Incomplete peak coverage. Epoch and timescale may change with new data."
        )
    if points < 5:
        flags.append("Few observations within the fitted half-maximum window.")
    if baseline_points < 6:
        flags.append(
            "Limited off-event baseline. Blending and event width may be degenerate."
        )
    if not data.direct:
        flags.append(
            "Signed difference flux without a reference. Absolute blend flux is unknown."
        )
    geometry = vetting["geometry_test"]
    if geometry["factor_three_degenerate"]:
        flags.append(
            "A threefold change in Einstein time fits within one χ² unit or better. "
            "The timescale and blend are not separately constrained."
        )
    elif vetting["weak_geometry"]:
        flags.append("Lens geometry is weakly constrained or at a fit boundary.")
    if geometry["local_baseline_points"] < 6 <= baseline_points:
        flags.append(
            "The peak window alone has fewer than six baseline points. "
            "Check for calibration shifts and refit the peak window separately."
        )
    if vetting["timescale_status"] == "threshold_overlap":
        flags.append("The Einstein time uncertainty crosses the short-event threshold.")
    if not m["converged"]:
        flags.append("Single-lens optimization reached its evaluation limit.")
    if any(
        row["blend_flux"] is not None
        and row["blend_flux"] < -3 * row.get("conditional_source_err", math.inf)
        for row in m["bands"].values()
    ):
        flags.append(
            "The model requires negative blend flux. Check calibration and degeneracy."
        )
    if info["error_scale"][primary] > 1.5:
        flags.append(
            "Measured scatter exceeds the reported errors in the primary band."
        )
    if chromatic["status"] == "inconsistent":
        flags.append(
            "Single-lens fits differ across bands. Uneven sampling of anomalies can mimic color effects."
        )
    elif chromatic["status"] != "consistent":
        flags.append("Insufficient independent band coverage to test achromaticity.")
    if short:
        flags.append(
            "A short Einstein time alone cannot identify a free-floating planet."
        )
    if m["reduced_chi2"] is not None and m["reduced_chi2"] > 2:
        flags.append(
            "Excess single-lens residuals. Inspect systematics and alternative models."
        )
    return flags


def _prior_rise(curve, config, primary, flare, reference):
    """Check whether a grossly inadequate flare hides a pre-existing rise.

    Use a single, deterministic prefix ending half a rise time before the
    fitted flare peak. This retrospective control is not a held-out forecast.
    Do not allow nested rescue tests or lower the ordinary support cuts.
    """
    if min(flare["reduced_chi2"] or 0, reference["reduced_chi2"] or 0) < 3:
        return None
    cutoff = flare["epoch"] - 0.5 * flare["rise_days"]
    earlier = curve.time < cutoff
    usable = curve.valid & (curve.band == primary)
    if (earlier & usable).sum() < max(30, config.min_points) or (
        ~earlier & usable
    ).sum() < 6:
        return None
    prefix = _search(
        curve.subset(earlier),
        config,
        deep=False,
        binary=False,
        allow_prior_rise=False,
    )
    if not prefix["signals"]:
        return None
    old = prefix["signals"][0]
    vet = old["vetting"]
    quality = old["single_lens"]["reduced_chi2"]
    if (
        old["primary_band"] != primary
        or old["stage"] != "rising"
        or vet["status"] != "partial"
        or vet["points_beyond_two_fwhm"] < 6
        or vet["delta_bic_vs_smooth_control"] < 10
        or old["snr"] < 15
        or quality is None
        or quality > 2.5
        or prefix["diagnostics"]["supported_points"] < 6
        or old["achromaticity"]["status"] == "inconsistent"
    ):
        return None
    return {
        "cutoff": cutoff,
        "last_epoch": old["baseline_end"],
        "points": prefix["diagnostics"]["used_points"],
        "snr": old["snr"],
        "reduced_chi2": quality,
        "delta_bic_vs_smooth_control": vet["delta_bic_vs_smooth_control"],
        "flare_delta_bic": reference["bic"] - flare["bic"],
    }


def _search(
    curve,
    config,
    *,
    deep,
    binary,
    allow_prior_rise=True,
    epoch=None,
    t_e_days=None,
    u0=None,
    anomaly_epoch=None,
):
    data, info = prepare(curve)
    info["mode"] = "targeted" if deep else "screen"
    info["time_system"] = curve.time_system

    def rejected(reason):
        return json_safe({"signals": [], "diagnostics": {**info, "reason": reason}})

    if data is None or max(map(len, data.groups.values())) < config.min_points:
        return rejected("Too few distinct usable epochs in any one band.")
    if (
        anomaly_epoch is not None
        and not data.origin <= anomaly_epoch <= data.origin + data.width
    ):
        raise ValueError("The requested anomaly is outside the observed interval.")
    peak, dip = triggers(data, config)
    if dip is not None:
        info["downward_snr"] = dip["snr"]
    if peak is None:
        return rejected(
            "No supported positive excursion above the screening threshold."
        )
    primary = peak["band"]
    info.update({"primary_band": primary, "trigger_snr": peak["snr"]})
    t0 = peak["epoch"] if epoch is None else epoch - data.origin
    width = peak["duration_hours"] / 24
    # For a rise or decline the centroid is biased towards the observed wing.
    pt = data.t[data.groups[primary]]
    if epoch is None and (peak["end"] == pt[-1] or peak["start"] == pt[0]):
        t0 = peak["peak_epoch"]
    point = fit_point(data, t0, width, u0=u0, t_e_days=t_e_days, deep=deep)
    visit = peak.get("visit_seed")
    if visit is not None:
        long_width = visit["duration_hours"] / 24
        edge = pt[-1] if visit["edge"] == "rising" else pt[0]
        # A still-rising event can peak beyond the observations. Keep the
        # ordinary trigger as a competing solution in case it really is short.
        guess = edge + (0.25 if visit["edge"] == "rising" else -0.25) * long_width
        alternative = fit_point(data, guess, long_width, deep=deep)
        use_visit = alternative.model["chi2"] < point.model["chi2"]
        info["visit_trigger"] = {
            "trigger_window_visits": visit["visit_count"],
            "total_visits": visit["visit_total"],
            "edge": visit["edge"],
            "duration_hours": visit["duration_hours"],
            "snr": visit["snr"],
            "selected": use_visit or "visit_count" in peak,
            "visit_only": "visit_count" in peak,
        }
        if use_visit:
            point = alternative
    null_z, _ = data.null
    null_chi2 = np.dot(null_z, null_z)
    alternatives = {
        "constant": {"status": "fitted", "chi2": null_chi2},
        "point_source": point.model,
        "finite_source": {"status": "not_run"},
        "two_source": {"status": "not_run"},
        "parallax": {"status": "not_run"},
        **controls(data, primary),
    }

    # Reserve finite-source optimization for short events, structured peak
    # residuals or a targeted reanalysis. Use unmodified chi2 for comparisons.
    preferred = point
    m = point.model
    near = np.abs(data.t - m["offset_days"]) < m["fwhm_days"]
    if deep or (
        near.sum() >= 5
        and (
            np.count_nonzero(near & (np.abs(point.residual) > 2.5)) >= 3
            or (m["t_e_days"] < config.short_event_days and m["reduced_chi2"] > 1.3)
        )
    ):
        finite = fit_finite(data, point, deep)
        alternatives["finite_source"] = finite.model
        if finite.model["converged"] and m["bic"] - finite.model["bic"] > 10:
            preferred = finite
    fit = robust_refit(data, preferred)
    m = fit.model
    ix = data.groups[primary]
    band = m["bands"][primary]
    predicted = fit.x[ix] * band["source_flux"]
    measured = data.f[ix] - band["baseline_flux"]
    # Count independent bright epochs near the measured peak. The tiny wings
    # of an implausibly sharp fit to one cosmic ray are insufficient support.
    support = (
        (measured > data.e[ix])
        & (predicted > data.e[ix])
        & (predicted > 0.10 * np.max(predicted))
    )
    gain = null_z**2 - fit.residual**2
    delta = float(np.sum(gain))
    leave_one = delta - np.max(gain)
    noise_scale = event_noise_scale(data, fit, primary)
    visit_supported = True
    if visit is not None and info["visit_trigger"]["selected"]:
        check = visit_evidence(pt, fit.residual[ix], gain[ix], support)
        info["visit_trigger"].update(check)
        noise_scale = max(noise_scale, check["noise_scale"])
        # When no contiguous trigger exists this alternative path must
        # independently exclude a single bad visit or pair of visits.
        if info["visit_trigger"]["visit_only"]:
            visit_supported = check["supported_visits"] >= 3 and check[
                "leave_two_visits_out_delta_chi2"
            ] >= max(0.1 * delta, 0.25 * noise_scale**2 * config.min_snr**2)
    effective_delta = delta / noise_scale**2
    snr = math.sqrt(max(0.0, effective_delta))
    info.update(
        {
            "supported_points": int(support.sum()),
            "delta_chi2": delta,
            "leave_one_out_delta_chi2": leave_one,
            "snr": snr,
            "event_noise_scale": noise_scale,
            "effective_delta_chi2": effective_delta,
        }
    )
    if (
        not visit_supported
        or snr < config.min_snr
        or effective_delta < config.min_delta_chi2
        or leave_one < max(0.1 * delta, 0.25 * noise_scale**2 * config.min_snr**2)
        or support.sum() < config.min_event_points
    ):
        return rejected(
            "Too few supporting epochs or insufficient signal after noise and outlier checks."
        )
    flare = fit_flare(data, fit, peak["peak_epoch"])
    alternatives["flare"] = flare.model
    alternatives["gaussian"] = fit_gaussian(data, fit).model
    alternatives["dimming"] = (
        fit_gaussian(data, fit, dip=dip).model
        if dip is not None
        else {"status": "not_run"}
    )
    reference = preferred.model
    stage, points, baseline_points = _coverage(data, fit, primary)
    prior_rise = None
    for name in (
        "linear",
        "periodic",
        "step",
        "quadratic",
        "dimming",
        "gaussian",
        "flare",
    ):
        control = alternatives[name]
        # A quadratic can approximate a rising lens wing. Veto only a
        # significant trough with measurements on both sides of its minimum.
        if name == "quadratic" and "trough_epoch" not in control:
            continue
        # Require some improvement over a well-fitting straight trend when
        # the decline (or rise) has yet to be observed.
        adequate_line = (
            name == "linear" and stage != "peaked" and control["reduced_chi2"] < 2.5
        )
        margin = 0 if adequate_line else 10
        if control.get("bic", math.inf) + margin < reference["bic"]:
            if name == "flare" and allow_prior_rise:
                prior_rise = _prior_rise(curve, config, primary, control, reference)
                if prior_rise:
                    info["prior_rise"] = prior_rise
                    continue
            info["alternative"] = name
            info["alternative_delta_bic"] = reference["bic"] - control["bic"]
            info["alternatives"] = alternatives
            return rejected(f"The {name} model is preferred over the single lens.")
    anomalies = find_anomalies(data, fit, config)
    selection = next((a for a in anomalies if a["near_event"]), None)
    if anomaly_epoch is not None:
        selected = next(
            (a for a in anomalies if a["start"] <= anomaly_epoch <= a["end"]), None
        )
        selection = {
            **(
                selected
                or {
                    "duration_hours": max(data.cadence * 3, 0.02 * m["t_e_days"]) * 24,
                    "sign": "unknown",
                    "band": primary,
                }
            ),
            "epoch": anomaly_epoch,
        }
    chromatic = achromaticity(data, preferred)
    vetting = _vetting(
        data, fit, primary, alternatives, reference, stage, points, baseline_points
    )
    vetting["photometry_checks"] = photometry_checks(curve, data, primary)
    if prior_rise:
        vetting.update(status="unresolved_variability", prior_rise=prior_rise)
    # Preserve the peak alert and fitted parameters for reproducibility even
    # when no duration class is defensible.
    if vetting["weak_geometry"] or vetting["status"] == "unresolved_variability":
        timescale_status = "unconstrained"
    elif abs(m["t_e_days"] - config.short_event_days) <= m["t_e_err_days"]:
        timescale_status = "threshold_overlap"
    else:
        timescale_status = "provisional"
    vetting.update(
        timescale_status=timescale_status, short_event_days=config.short_event_days
    )
    short = (
        timescale_status == "provisional" and m["t_e_days"] < config.short_event_days
    )
    flags = _candidate_flags(
        data,
        info,
        fit,
        primary,
        stage,
        points,
        baseline_points,
        chromatic,
        short,
        vetting,
    )
    if vetting["status"] == "unresolved_variability":
        flags.insert(
            0, "Unresolved brightness variation. The lens timescale is unreliable."
        )
    if prior_rise:
        flags.insert(
            1,
            "A flare fits better overall but leaves large residuals. Inspect the earlier rise separately.",
        )
    if vetting["span_over_fwhm"] < 1:
        flags.append("The fitted peak width exceeds the observed time span.")
    if vetting["all_elevated"]:
        flags.append(
            "Almost all epochs are magnified in this fit. An unmagnified baseline is missing."
        )
    if vetting["nonpositive_direct_baseline"]:
        flags.append("The fitted direct-flux baseline is nonpositive.")
    if not prior_rise and vetting["delta_bic_vs_smooth_control"] < 10:
        flags.append("Smooth brightness variation fits comparably well.")
    if vetting["competitive_trough"]:
        flags.append(
            "A brightness minimum also fits these observations. Check for recovery from a dimming."
        )
    checks = vetting["photometry_checks"]
    if "aperture_flux" in checks and checks["aperture_flux"]["pearson_r"] < 0.3:
        flags.append(
            "Aperture photometry shows little agreement with the brightness change."
        )
    if any(
        abs(row["pearson_r"]) > 0.7
        for key, row in checks.items()
        if key not in ("raw_flux", "aperture_flux")
    ):
        flags.append(
            "Flux correlates with position or photometric corrections. Inspect the images."
        )
    if noise_scale > 2:
        flags.append(
            "Residuals are correlated. The event statistic includes a block-noise correction."
        )
    if dip is not None and dip["snr"] > 1.2 * peak["snr"]:
        flags.append(
            "A stronger downward excursion is present. Check eclipses and baseline stability."
        )
    if anomalies:
        flags.append(
            "Localized residuals need independent checks. Timing errors assume a single lens."
        )
    if deep:
        from .lens_parallax import fit_parallax

        parallax = fit_parallax(curve, data, preferred)
        if preferred is not point and parallax["status"] == "fitted":
            # Observer motion can masquerade as source extension.
            alternate = fit_parallax(curve, data, point)
            if alternate.get("bic", math.inf) < parallax["bic"]:
                parallax = alternate
                parallax["delta_chi2"] = reference["chi2"] - parallax["chi2"]
                parallax["delta_bic"] = reference["bic"] - parallax["bic"]
        alternatives["parallax"] = parallax
        if parallax.get("delta_bic", 0.0) > 10:
            flags.append(
                "Observer motion improves the single-lens fit. Check parallax degeneracies."
            )
        positive = next(
            (a for a in anomalies if a["sign"] == "positive" and a["near_event"]), None
        )
        alt_seed = (
            (selection if anomaly_epoch is not None else positive)
            or selection
            or {
                "epoch": m["epoch"] + m["fwhm_days"] / 2,
                "duration_hours": m["fwhm_days"] * 8,
            }
        )
        two = fit_two_sources(data, fit, alt_seed)
        alternatives["two_source"] = two.model
        if two.model["bic"] + 10 < reference["bic"]:
            flags.append("Two magnified sources improve the single-lens description.")
    binary_fit = {"status": "not_run"}
    if binary:
        from .lens_binary import fit_binary
        from .lens_solution import check_solution

        binary_fit = fit_binary(data, fit, reference, selection, config)
        if binary_fit["status"] == "fitted":
            best = binary_fit["best"]
            best["delta_bic_vs_two_source"] = (
                alternatives["two_source"]["bic"] - best["bic"]
            )
            flags.append(
                "Static binary-lens solutions are local fits. Check alternative geometries."
            )
            if parallax["status"] == "fitted":
                best["delta_bic_vs_parallax"] = parallax["bic"] - best["bic"]
                if best["delta_bic_vs_parallax"] <= 10:
                    flags.append(
                        "The binary lens is not clearly preferred over single-lens parallax."
                    )
            if not best["converged"] or best["at_bound"]:
                flags.append(
                    "The binary solution reached a search limit. Its parameters may be unreliable."
                )
            if binary_fit["competing_geometries"]:
                flags.append("Multiple binary geometries fit comparably well.")
            if best["delta_bic"] <= 10:
                flags.append(
                    "The binary lens is not clearly preferred over a single lens."
                )
            if best["delta_bic_vs_two_source"] <= 10:
                flags.append(
                    "The binary lens is not clearly preferred over two sources."
                )
            check = check_solution(data, binary_fit, preferred.residual)
            binary_fit["mass_ratio_check"] = check
            if check["status"] == "unconstrained":
                flags.append(
                    "Treat the mass ratio as a trial value. Review the binary fit checks."
                )
        else:
            flags.append(binary_fit["reason"])
    duration = m["fwhm_days"] * 24
    event = {
        "epoch": m["epoch"],
        "start": m["epoch"] - m["fwhm_days"] / 2,
        "end": m["epoch"] + m["fwhm_days"] / 2,
        "points": points,
        "snr": snr,
        "duration_hours": duration,
        "stage": stage,
    }
    signal = {
        "kind": "short_lens" if short else "microlensing",
        "source_id": curve.source_id,
        "time_system": curve.time_system,
        "flux_kind": info["flux_kind"],
        "primary_band": primary,
        "band": primary,
        "period_days": None,
        "baseline_start": data.origin,
        "baseline_end": data.origin + data.t[-1],
        "flux_unit": curve.metadata.get("flux_unit"),
        "error_scale": info["error_scale"],
        "input_flux_kind": curve.flux_kind,
        "reference_added": info["reference_added"],
        "uncertainty_method": "local_single_lens_profile_covariance",
        "depth": None,
        "depth_err": None,
        "duration_hours": duration,
        "snr": snr,
        "event_count": 1,
        "events": [event],
        "stage": stage,
        "flags": flags,
        "delta_chi2": delta,
        "leave_one_out_delta_chi2": leave_one,
        "single_lens": m,
        "alternatives": alternatives,
        "achromaticity": chromatic,
        "vetting": vetting,
        "event_noise_scale": noise_scale,
        "effective_delta_chi2": effective_delta,
        "binary_lens": binary_fit,
        "anomalies": anomalies,
        **{
            k: m[k]
            for k in (
                "epoch",
                "epoch_err_days",
                "t_e_days",
                "t_e_err_days",
                "u0",
                "rho",
            )
        },
    }
    return json_safe({"signals": [signal], "diagnostics": info})
