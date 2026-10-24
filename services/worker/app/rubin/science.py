"""Sparse, multiband photometry using Astropy BLS and batman, with explicit limits.

The combined search assumes a common fractional transit depth after independent
band normalization. Band depths and sampling are retained as evidence; a score
is a screening statistic, never a probability of an exoplanet.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
import time
import warnings

import numpy as np
from astropy.coordinates import EarthLocation, SkyCoord, solar_system_ephemeris
from astropy import units as u
from astropy.time import Time
from astropy.timeseries import BoxLeastSquares
from astropy.utils import iers
from scipy.optimize import least_squares

from .adapter import RubinError
from .models import SearchConfig

TIME_OFFSET = 2457000.0
SITE = {"longitude_deg": -70.7494, "latitude_deg": -30.2446, "height_m": 2663.0}


@dataclass
class Curve:
    time: np.ndarray  # BJD_TDB - TIME_OFFSET
    flux: np.ndarray  # native direct-image PSF flux (nJy), including signed values
    error: np.ndarray
    band: np.ndarray
    exposure: np.ndarray  # actual Visit.expTime, seconds; NOT gaps between visits
    visit: np.ndarray
    native_mjd: np.ndarray
    metadata: dict

    def subset(self, mask):
        return Curve(*(getattr(self, name)[mask] for name in
                       ("time", "flux", "error", "band", "exposure", "visit", "native_mjd")),
                     metadata=dict(self.metadata))

    def rows(self):
        return [{"bjd_tdb": float(t + TIME_OFFSET), "mjd_tai": float(mjd), "flux_njy": float(f),
                 "error_njy": float(e), "band": str(b), "exposure_seconds": float(x), "visit": str(v)}
                for t, mjd, f, e, b, x, v in zip(self.time, self.native_mjd, self.flux, self.error,
                                               self.band, self.exposure, self.visit)]


def barycentric_time(mjd_tai, ra, dec):
    location = EarthLocation.from_geodetic(SITE["longitude_deg"] * u.deg,
                                         SITE["latitude_deg"] * u.deg, SITE["height_m"] * u.m)
    # Reproducible bundled IERS/ephemeris, with warnings saved. No hidden network
    # downloads and no conversion from TAI by simply relabelling it as TDB.
    with warnings.catch_warnings(record=True) as caught, iers.conf.set_temp("auto_download", False), \
            solar_system_ephemeris.set("builtin"):
        times = Time(mjd_tai, format="mjd", scale="tai", location=location)
        corrected = times.tdb + times.light_travel_time(SkyCoord(ra=ra * u.deg, dec=dec * u.deg), kind="barycentric")
        relative = np.asarray((corrected - Time(TIME_OFFSET, format="jd", scale="tdb")).to_value(u.day))
    return relative, {"native": "MJD TAI", "converted": "BJD TDB", "offset": TIME_OFFSET,
                      "site": SITE, "ephemeris": "builtin", "iers_auto_download": False,
                      "warnings": sorted(set(str(w.message) for w in caught))}


def prepare(rows, provenance):
    def numbers(name):
        return np.asarray(np.ma.filled(np.ma.asarray(rows[name], dtype=float), np.nan))

    t, flux, error, exposure = (numbers(n) for n in ("expMidptMJD", "psfFlux", "psfFluxErr", "expTime"))
    band = np.asarray(np.ma.filled(rows["band"], ""), dtype=str)
    visit = np.asarray([str(int(v)) if not np.ma.is_masked(v) else "" for v in rows["visit"]])
    valid = (np.isfinite(t) & np.isfinite(flux) & np.isfinite(error) & (error > 0)
             & np.isfinite(exposure) & (exposure > 0) & (exposure < 3600)
             & np.isin(band, list("ugrizy")) & (visit != ""))
    rejected = {"invalid_measurement": int((~valid).sum())}
    for name in provenance["quality_columns"]:
        bad = np.asarray(np.ma.filled(rows[name], True), dtype=bool)
        rejected[name] = int(bad.sum())
        valid &= ~bad
    # A footprint may have duplicate detector records. Keep the smallest formal
    # error per band/visit; never count one exposure twice as independent evidence.
    keep, seen = [], set()
    for i in np.argsort(error, kind="stable"):
        key = (visit[i], band[i])
        if valid[i] and key not in seen:
            keep.append(int(i))
            seen.add(key)
    rejected["duplicate_visit"] = int(valid.sum()) - len(keep)
    keep = np.asarray(sorted(keep, key=lambda i: t[i]), dtype=int)
    if len(keep) < 3:
        raise RubinError("Fewer than three usable measurements after quality filtering")
    source = provenance["source"]
    times, timing = barycentric_time(t[keep], source["ra"], source["dec"])
    metadata = {**provenance, "input_rows": len(rows), "usable_rows": len(keep),
                "rejections": rejected, "time_conversion": timing,
                "signed_flux_preserved": True, "quality_counts_overlap": True}
    return Curve(times, flux[keep], error[keep], band[keep], exposure[keep], visit[keep], t[keep], metadata)


def normalize(curve: Curve, config: SearchConfig):
    keep = np.zeros(len(curve.time), dtype=bool)
    dropped, baselines = {}, {}
    for band in np.unique(curve.band):
        mask = curve.band == band
        baseline = float(np.median(curve.flux[mask]))
        if mask.sum() < config.min_band_points or baseline <= 0:
            dropped[str(band)] = "Too few measurements or nonpositive median direct flux"
        else:
            keep |= mask
            baselines[str(band)] = baseline
    data = curve.subset(keep)
    if len(data.time) < config.min_points or np.ptp(data.time) <= 0:
        raise RubinError("Insufficient usable photometry for the declared search policy")
    trend = np.empty(len(data.time))
    for band, baseline in baselines.items():
        mask = data.band == band
        trend[mask] = baseline
        if config.detrending == "band_linear":
            x = (data.time[mask] - np.median(data.time[mask])) / np.ptp(data.time)
            y, err = data.flux[mask] / baseline, data.error[mask] / baseline
            fit = least_squares(lambda p: (y - p[0] - p[1] * x) / err,
                                [1., 0.], loss="soft_l1", f_scale=2., max_nfev=100)
            model = fit.x[0] + fit.x[1] * x
            if not fit.success or np.any(model <= 0):
                raise RubinError("Per-band baseline fit failed")
            trend[mask] = baseline * model
    return data, data.flux / trend, data.error / trend, {
        "method": config.detrending, "band_baseline_njy": baselines, "dropped_bands": dropped,
        "baseline_days": float(np.ptp(data.time)), "points": len(data.time),
        "median_magnitude_ab": {b: float(31.4 - 2.5 * np.log10(f)) for b, f in baselines.items()},
    }


def phase_distance(t, period, epoch):
    return (np.asarray(t) - epoch + period / 2) % period - period / 2


def coverage(curve, period, epoch, duration, config):
    inside = np.abs(phase_distance(curve.time, period, epoch)) <= duration / 2
    ids, counts = np.unique(np.rint((curve.time[inside] - epoch) / period).astype(int), return_counts=True)
    nights = len(np.unique(np.floor(curve.native_mjd[inside] - .5)))
    return {"in_transit_points": int(inside.sum()), "events": len(ids),
            "events_with_two_points": int((counts >= 2).sum()),
            "event_counts": {str(i): int(n) for i, n in zip(ids, counts)},
            "observing_nights": nights,
            "eligible": bool(inside.sum() >= config.min_in_transit and len(ids) >= config.min_events and nights >= config.min_nights),
            "rule": {"min_events": config.min_events, "min_in_transit": config.min_in_transit, "min_nights": config.min_nights}}


def _depth(y, error, inside, outside):
    if inside.sum() < 2 or outside.sum() < 3:
        return None
    wi, wo = 1 / error[inside] ** 2, 1 / error[outside] ** 2
    depth = np.average(y[outside], weights=wo) - np.average(y[inside], weights=wi)
    err = np.sqrt(1 / wi.sum() + 1 / wo.sum())
    return {"depth_ppm": float(depth * 1e6), "error_ppm": float(err * 1e6),
            "snr": float(depth / err), "points": int(inside.sum())}


def evidence(data, y, error, period, epoch, duration, config):
    phase = phase_distance(data.time, period, epoch)
    inside, outside = np.abs(phase) <= duration / 2, np.abs(phase) > duration
    cov = coverage(data, period, epoch, duration, config)
    events = np.rint((data.time - epoch) / period).astype(int)
    weights = 1 / error[inside] ** 2
    event_weights = [float(weights[events[inside] == i].sum()) for i in np.unique(events[inside])]
    concentration = max(event_weights) / sum(event_weights) if event_weights else 1.
    odd = _depth(y, error, inside & (events % 2 != 0), outside)
    even = _depth(y, error, inside & (events % 2 == 0), outside)
    secondary = _depth(y, error, np.abs(np.abs(phase) - period / 2) <= duration / 2,
                       outside & (np.abs(phase) < period / 2 - duration))
    odd_even_sigma = (abs(odd["depth_ppm"] - even["depth_ppm"]) /
                      math.hypot(odd["error_ppm"], even["error_ppm"])) if odd and even else None
    band_depths = {str(b): _depth(y, error, inside & (data.band == b), outside & (data.band == b))
                   for b in np.unique(data.band)}
    concerns = []
    if not cov["eligible"]:
        concerns.append("Insufficient independent transit coverage")
    if concentration > config.max_single_event_fraction:
        concerns.append("One event dominates the formal transit weight")
    return {"coverage": cov, "single_event_weight_fraction": float(concentration), "odd_even_sigma": odd_even_sigma,
            "secondary": secondary, "band_depths": band_depths, "concerns": concerns,
            "odd_even_status": "measured" if odd and even else "not_evaluated",
            "secondary_status": "measured" if secondary else "not_evaluated",
            "source_attribution": "not_evaluated", "planet_validation": "not_evaluated",
            "caveat": "Formal errors assume independent measurements; sparse coverage and correlated noise can inflate significance"}


def leo_metrics(data, y, error, candidate):
    """Use upstream flux metrics only where the timescale has sampled neighbours.

    No dense-cadence gap/RUBBLE cuts, TESS pixel models, median-gap exposures,
    fabricated stellar parameters or upstream TESS population thresholds.
    """
    duration = candidate["duration"]
    neighbours = np.searchsorted(data.time, data.time + duration / 2, side="right") - np.searchsorted(
        data.time, data.time - duration / 2, side="left")
    if np.count_nonzero(neighbours >= 2) < 30:
        return {"status": "not_evaluated", "reason": "Too few neighbouring samples to estimate noise on the transit timescale"}
    try:
        from leo_vetter.main import TCELightCurve
        from leo_vetter.oddeven import box
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            # LEO's numeric TIC slot is an unused placeholder, never a Rubin ID.
            tlc = TCELightCurve(0, data.time, y, y, error, candidate["period"], candidate["epoch"], duration)
            tlc.get_SES_MES()
            box(tlc)
        names = ("MES", "SHP", "sig_w", "sig_r", "sig_dep", "odd_dep", "even_dep", "odd_dep_err", "even_dep_err")
        metrics = {k: float(tlc.metrics[k]) if np.isfinite(tlc.metrics.get(k, np.nan)) else None for k in names}
        return {"status": "diagnostic_only", "metrics": metrics, "thresholds_applied": False,
                "reason": "LEO noise and odd/even diagnostics require Rubin calibration; sparse sampling can bias the noise estimate"}
    except ImportError:
        return {"status": "not_evaluated", "reason": "leo-vetter dependency is unavailable"}
    except (ValueError, ArithmeticError, IndexError):
        return {"status": "not_evaluated", "reason": "Noise diagnostics were not identifiable from these measurements"}


def search(curve, config: SearchConfig, checkpoint=lambda *_: None):
    started = time.monotonic()
    data, y, error, baseline = normalize(curve, config)
    duration = np.array(config.durations_hours) / 24
    span = float(np.ptp(data.time))
    if config.min_period >= span / 2:
        raise RubinError("Time baseline is too short for two cycles at the minimum period")
    maximum = min(config.max_period, span / 2)
    df = config.frequency_factor * duration.min() / span ** 2
    n = int(np.ceil((1 / config.min_period - 1 / maximum) / df)) + 1
    if n > config.max_trials:
        raise RubinError(f"Search needs {n:,} period trials, above the declared {config.max_trials:,} limit; revise and refreeze the grid")
    model = BoxLeastSquares(data.time, y, dy=error)
    peaks, overview = [], []
    # Streaming grid avoids allocating millions of result dictionaries and allows
    # process-level pause/cancel between bounded chunks.
    for start in range(0, n, 4096):
        checkpoint("search", {"completed_trials": start, "total_trials": n})
        frequencies = 1 / maximum + np.arange(start, min(n, start + 4096)) * df
        periods = 1 / frequencies[frequencies <= 1 / config.min_period]
        if not len(periods):
            continue
        result = model.power(periods, duration, objective="snr", method="fast", oversample=10)
        finite = np.isfinite(result.power)
        # Keep local maxima, not just the largest adjacent grid cells.
        power = np.asarray(result.power)
        maxima = finite & (power >= np.r_[-np.inf, power[:-1]]) & (power >= np.r_[power[1:], -np.inf])
        indices = np.flatnonzero(maxima)
        indices = indices[np.argsort(power[indices])[-config.top_peaks * 8:]]
        for i in indices:
            peaks.append({"period": float(result.period[i]), "epoch": float(result.transit_time[i]),
                          "duration": float(result.duration[i]), "snr": float(result.depth_snr[i]),
                          "depth_ppm": float(result.depth[i] * 1e6), "depth_error_ppm": float(result.depth_err[i] * 1e6)})
        # Overview preserves the strongest peak in each bin, not a misleading
        # stride sample that can omit a narrow transit peak.
        for chunk in np.array_split(np.flatnonzero(finite), max(1, int(len(periods) / 128))):
            if len(chunk):
                i = chunk[np.argmax(power[chunk])]
                overview.append([float(result.period[i]), float(power[i])])
        peaks = sorted(peaks, key=lambda p: p["snr"], reverse=True)[:config.top_peaks * 100]
    candidates = []
    for peak in sorted(peaks, key=lambda p: p["snr"], reverse=True):
        if any(abs(1 / peak["period"] - 1 / p["period"]) * span < max(peak["duration"] / peak["period"], 0.01)
               for p in candidates):
            continue
        checks = evidence(data, y, error, peak["period"], peak["epoch"], peak["duration"], config)
        peak.update(rank=len(candidates) + 1, epoch_bjd_tdb=peak["epoch"] + TIME_OFFSET,
                    duration_hours=peak["duration"] * 24, evidence=checks,
                    passes_screen=peak["snr"] >= config.snr_threshold and not checks["concerns"])
        peak["alias_periods_days"] = {"half": peak["period"] / 2, "double": peak["period"] * 2,
                                     "one_day_minus": 1 / abs(1 / peak["period"] - 1) if abs(1 / peak["period"] - 1) > 1e-9 else None,
                                     "one_day_plus": 1 / (1 / peak["period"] + 1)}
        candidates.append(peak)
        if len(candidates) == config.top_peaks:
            break
    if candidates:
        candidates[0]["leo"] = leo_metrics(data, y, error, candidates[0])
    return {"candidates": candidates, "normalization": baseline, "periodogram": overview,
            "trials": n, "grid": {"frequency_step": df, "minimum_period": config.min_period,
                                   "maximum_period": maximum, "requested_maximum_period": config.max_period,
                                   "durations_hours": config.durations_hours, "objective": "snr", "oversample": 10},
            "runtime_seconds": time.monotonic() - started, "measured_points": len(data.time),
            "method": "Astropy BoxLeastSquares; independent band baselines; common fractional depth",
            "calibration": "Uncalibrated on Rubin; score is not a probability"}


def transit_model(curve, truth, supersample=9):
    import batman
    period, duration = truth["period"], truth["duration_hours"] / 24
    radius, impact = math.sqrt(truth["depth_ppm"] / 1e6), truth.get("impact", 0.3)
    axis = math.sqrt(impact ** 2 + ((1 + radius) ** 2 - impact ** 2) / math.sin(math.pi * duration / period) ** 2)
    params = batman.TransitParams()
    params.t0, params.per, params.rp, params.a = truth["epoch_bjd_tdb"] - TIME_OFFSET, period, radius, axis
    params.inc, params.ecc, params.w = math.degrees(math.acos(impact / axis)), 0., 90.
    params.limb_dark = "quadratic"
    # Midpoint quadrature with each row's actual exposure length. Grouping by
    # filter permits explicit band-dependent LD without a dense-cadence premise.
    offsets = (np.arange(supersample) + .5) / supersample - .5
    result = np.ones(len(curve.time))
    for band in np.unique(curve.band):
        mask = curve.band == band
        params.u = truth.get("limb_darkening", {}).get(str(band), [.3, .2])
        times = (curve.time[mask, None] + offsets * curve.exposure[mask, None] / 86400).ravel()
        result[mask] = batman.TransitModel(params, times).light_curve(params).reshape((-1, supersample)).mean(axis=1)
    return result


def inject(curve, truth):
    model = transit_model(curve, truth)
    baseline = np.empty(len(curve.flux))
    for b in np.unique(curve.band):
        mask = curve.band == b
        baseline[mask] = np.median(curve.flux[mask])
    # Add the model deficit to the measured flux: preserve actual noise/systematics
    # and uncertainties. Every search subsequently recomputes its own baseline.
    return replace(curve, flux=curve.flux + baseline * (model - 1),
                   metadata={**curve.metadata, "injection": truth, "injection_stage": "before_normalization"})


def fit_shape(curve, candidate, config):
    """Conditional batman fit for inspection, without fabricating stellar inputs.

    Fixed impact/limb darkening describe an illustrative shape. This is not a
    measured radius, density, posterior or planet-validation probability.
    """
    data, y, error, _ = normalize(curve, config)
    p, epoch, duration = candidate["period"], candidate["epoch"], candidate["duration"]
    phase = phase_distance(data.time, p, epoch)
    inside = np.abs(phase) <= duration / 2
    bins = np.unique(np.floor((phase[inside] / duration + .5) * 5))
    if inside.sum() < 20 or len(bins) < 4 or candidate["evidence"]["coverage"]["events"] < 3:
        return {"status": "not_evaluated", "reason": "Too little sampled transit shape for a four-parameter model"}
    near = np.abs(phase) <= 2 * duration
    subset, flux, uncertainty = data.subset(near), y[near], error[near]
    period_window = min(p * .01, duration * p / (2 * np.ptp(data.time)))
    initial_depth = float(np.clip(candidate["depth_ppm"], 100, 500000))
    def truth(parameters):
        return {"period": parameters[0], "epoch_bjd_tdb": epoch + parameters[1] + TIME_OFFSET,
                "duration_hours": parameters[2] * 24, "depth_ppm": np.exp(parameters[3]), "impact": .3}
    def residual(parameters):
        return (flux - transit_model(subset, truth(parameters))) / uncertainty
    try:
        fit = least_squares(residual, [p, 0, duration, np.log(initial_depth)],
                            bounds=([p - period_window, -duration, duration / 2, np.log(10)],
                                    [p + period_window, duration, min(duration * 2, (p - period_window) / 4), np.log(900000)]),
                            x_scale="jac", max_nfev=100)
    except (ValueError, ArithmeticError):
        return {"status": "not_evaluated", "reason": "Conditional shape fit was not identifiable"}
    if not fit.success or not np.all(np.isfinite(fit.x)):
        return {"status": "not_evaluated", "reason": "Conditional shape fit did not converge within its limit"}
    return {"status": "conditional_fit", "parameters": {k: float(v) for k, v in truth(fit.x).items()},
            "reduced_chi_square": float(np.sum(fit.fun ** 2) / max(1, len(fit.fun) - 4)),
            "points": len(flux), "evaluations": fit.nfev,
            "at_parameter_bound": bool(np.any(fit.active_mask)),
            "assumptions": "Circular orbit, impact 0.3 and quadratic LD [0.3,0.2] in every band; actual exposure integration",
            "reason": "Illustrative flux-shape fit only; no stellar-radius inference or calibrated parameter uncertainty"}
