"""Compare a frozen Roman catalog signal to another reduction of the same photons.

Only exact exposure IDs may pair. Estimates are dimensionless, with separate
errors for each extraction. Their shared noise precludes combining detections
as independent evidence.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass

import numpy as np
from scipy.stats import rankdata

from .lens_physics import single_excess
from .models import LightCurve, json_safe
from .photometry import _sky_position

_LENSES = {"microlensing", "short_lens"}
_DAY = 86400.0
_MAX_SEPARATION = 0.08
_MAX_TIME_DELTA = 0.5


class _Mismatch(ValueError):
    pass


def _number(value):
    if value is None or isinstance(value, (bool, np.bool_)):
        return None
    try:
        z = float(value)
        return z if math.isfinite(z) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _unit(curve):
    name = str(curve.metadata.get("flux_unit") or "").strip()
    normalized = name.casefold().replace(" ", "")
    if (
        normalized.startswith("mag")
        or normalized.endswith("mag")
        or any(s in normalized for s in ("magnitude", "dex", "log10", "decibel"))
    ):
        raise _Mismatch("Both reductions must supply linear fluxes.")
    return name[:64] or None


def _ids(curve):
    ids = curve.exposure_id
    if (
        ids is None
        or not len(ids)
        or any(
            not label.strip()
            or label.strip() != label
            or label.lower() in {"none", "null", "nan"}
            for label in ids
        )
    ):
        raise _Mismatch("Both reductions need unambiguous exposure identifiers.")
    mapping = {str(name): i for i, name in enumerate(ids)}
    if len(mapping) != len(ids):
        raise _Mismatch("Repeated exposure identifier in one extraction.")
    return mapping


def _separation(catalog, image, times):
    if catalog.source.ra_deg is None or image.source.ra_deg is None:
        raise _Mismatch(
            "Both targets require ICRS coordinates to verify the association."
        )

    def direction(source, year):
        try:
            a, d = np.radians(_sky_position(source, year))
        except (ValueError, TypeError, OverflowError) as exc:
            raise _Mismatch("Invalid proper motion or reference epoch.") from exc
        return np.array([np.cos(a) * np.cos(d), np.sin(a) * np.cos(d), np.sin(d)])

    origin = 51544.5 if catalog.time_system.startswith("MJD") else 2451545.0
    years = 2000.0 + (np.array([np.min(times), np.max(times)]) - origin) / 365.25
    chord = max(
        np.linalg.norm(direction(catalog.source, t) - direction(image.source, t))
        for t in years
    )
    return float(2 * np.rad2deg(np.arcsin(np.clip(chord / 2, 0, 1))) * 3600)


def _detectors(curve, idx):
    if "detector" in curve.extras:
        values = curve.extras["detector"][idx]
    else:
        values = [curve.source.metadata.get("detector", curve.metadata.get("detector"))]
    result = set()
    for value in values:
        if value is None:
            continue
        n = _number(str(value).upper().removeprefix("WFI").removeprefix("SCA"))
        if n is not None and n > 0:
            result.add(n)
    return result


def _extra(curve, key, indices):
    # LightCurve accepts serialized string columns as well as numeric arrays.
    try:
        return np.asarray(curve.extras[key][indices], dtype=float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise _Mismatch(f"Invalid numeric measurement column {key}.") from exc


def _direct(curve):
    if curve.flux_kind == "difference" and curve.reference_flux is None:
        raise _Mismatch(
            "Signed differences need reference fluxes for a fractional comparison."
        )
    return curve.direct_flux


def _pairs(catalog, image, signal, result):
    metrics, provenance = result["metrics"], result["provenance"]
    if (
        catalog.source_id != image.source_id
        or signal.get("source_id", catalog.source_id) != catalog.source_id
    ):
        raise _Mismatch(
            "The two reductions and signal must refer to the same source ID."
        )
    if (
        catalog.time_system != image.time_system
        or signal.get("time_system", catalog.time_system) != catalog.time_system
    ):
        raise _Mismatch("The curves and frozen signal must use one time system.")
    a, b = _ids(catalog), _ids(image)
    common = [name for name in a if name in b]
    result["shared_count"] = len(common)
    if not common:
        raise _Mismatch("No shared exposure IDs. Time alone cannot identify a pair.")
    ca = np.array([a[name] for name in common])
    im = np.array([b[name] for name in common])
    if np.any(catalog.band[ca] != image.band[im]):
        raise _Mismatch("A shared exposure has conflicting filters.")
    band = signal.get("primary_band") or signal.get("band")
    available = np.unique(catalog.band[ca])
    if not band and len(available) == 1:
        band = str(available[0])
    if not isinstance(band, str) or band not in available:
        raise _Mismatch("The signal needs a filter present in both reductions.")
    select = catalog.band[ca] == band
    ca, im = ca[select], im[select]
    provenance.update(
        band=band,
        time_system=catalog.time_system,
        source_id=catalog.source_id,
        catalog_unit=_unit(catalog),
        image_unit=_unit(image),
        catalog_measurement=str(catalog.metadata.get("photometry") or "")[:64],
        image_measurement=str(image.metadata.get("photometry") or "")[:64],
    )
    if not provenance["catalog_unit"] or not provenance["image_unit"]:
        result["flags"].append("A flux unit is unspecified. Linear flux was assumed.")
    if provenance["catalog_unit"] != provenance["image_unit"]:
        result["flags"].append(
            "Flux units differ. Only fractional variations are compared."
        )
    if catalog is image:
        raise _Mismatch("A single curve cannot serve as two extractions.")
    det = _detectors(catalog, ca) | _detectors(image, im)
    if len(det) > 1:
        raise _Mismatch("Shared exposures must belong to the same detector.")
    if det:
        provenance["detector"] = next(iter(det))
    times = catalog.time[ca]
    epoch = _number(signal.get("epoch"))
    is_mjd = catalog.time_system.startswith("MJD")
    # Julian and modified Julian dates are separated by 2,400,000.5 days.
    if (epoch is not None and (abs(epoch) < 1e6) != is_mjd) or np.any(
        (np.abs(times) < 1e6) != is_mjd
    ):
        raise _Mismatch("Absolute days disagree with the declared time system.")
    separation = _separation(catalog, image, times)
    metrics["separation_arcsec"] = separation
    if not np.isfinite(separation) or separation > _MAX_SEPARATION:
        raise _Mismatch("The target positions disagree by more than 0.08 arcsec.")
    delta = np.abs(times - image.time[im]) * _DAY
    metrics["max_time_delta_s"] = float(delta.max())
    if delta.max() > _MAX_TIME_DELTA:
        raise _Mismatch("A shared exposure has inconsistent midpoint times.")
    if len(np.unique(times)) != len(times) or len(np.unique(image.time[im])) != len(im):
        raise _Mismatch("Distinct exposure IDs reuse the same midpoint.")
    for u, v in (
        ("mjd_utc", "mid_mjd_utc"),
        ("mid_mjd_utc", "mid_mjd_utc"),
        ("mid_mjd_utc", "mjd_utc"),
        ("mjd_utc", "mjd_utc"),
    ):
        if u in catalog.extras and v in image.extras:
            diff = np.abs(_extra(catalog, u, ca) - _extra(image, v, im)) * _DAY
            if np.any(np.isfinite(diff) & (diff > _MAX_TIME_DELTA)):
                raise _Mismatch("Recorded UTC midpoints disagree for shared exposures.")
    raw_a, raw_b = _direct(catalog), _direct(image)
    va = catalog.valid[ca] & np.isfinite(raw_a[ca])
    vb = image.valid[im] & np.isfinite(raw_b[im])
    both = va & vb
    if np.any(both & (abs(catalog.exposure_s[ca] - image.exposure_s[im]) > 0.05)):
        raise _Mismatch("Shared exposures have inconsistent integration lengths.")
    metrics.update(
        selected_count=len(ca),
        catalog_valid_count=int(va.sum()),
        image_valid_count=int(vb.sum()),
        catalog_only_count=len(a) - len(common),
        image_only_count=len(b) - len(common),
    )
    ca, im = ca[both], im[both]
    result["paired_count"] = len(ca)
    provenance["same_photons"] = True
    labels = catalog.exposure_id[ca].tolist()
    provenance["paired_ids_sha256"] = hashlib.sha256(
        json.dumps(labels, separators=(",", ":")).encode()
    ).hexdigest()
    provenance["example_exposure_ids"] = [x[:96] for x in labels[:4]]
    if not both.all():
        result["flags"].append(
            "One or both reductions rejected some shared measurements."
        )
    return ca, im, raw_a[ca], raw_b[im]


def _correlation(x, y):
    if len(x) < 3:
        return None
    x, y = x - x.mean(), y - y.mean()
    scale = np.linalg.norm(x) * np.linalg.norm(y)
    if scale < 1e-24:
        return None
    return float(np.clip((x @ y) / scale, -1, 1))


def _variations(x, y, labels, metrics, flags):
    diff = x - y
    metrics.update(
        pearson_r=_correlation(x, y),
        spearman_r=_correlation(rankdata(x), rankdata(y)),
        normalized_rms_difference=np.sqrt(np.mean(diff**2)),
        median_abs_difference=np.median(abs(diff)),
        catalog_fractional_scatter=np.std(x),
        image_fractional_scatter=np.std(y),
        max_abs_difference=np.max(abs(diff)),
        largest_difference_exposure=str(labels[np.argmax(abs(diff))])[:96],
    )
    r = metrics["pearson_r"]
    if len(x) < 4 or r is None:
        return
    x, y = x - x.mean(), y - y.mean()
    factor = len(x) / (len(x) - 1)
    vx = x @ x - factor * x * x
    vy = y @ y - factor * y * y
    supported = (vx > 1e-12 * (x @ x)) & (vy > 1e-12 * (y @ y))
    drop = np.full(len(x), np.nan)
    drop[supported] = (x @ y - factor * x * y)[supported] / np.sqrt(
        vx[supported] * vy[supported]
    )
    if supported.all():
        k = np.argmax(abs(drop - r))
        metrics.update(
            correlation_without_most_influential=float(np.clip(drop[k], -1, 1)),
            most_influential_exposure=str(labels[k])[:96],
        )
        sensitive = abs(drop[k] - r) > 0.35
    else:
        k = np.flatnonzero(~supported)[0]
        metrics["most_influential_exposure"] = str(labels[k])[:96]
        sensitive = True
    metrics["correlation_single_point_sensitive"] = bool(sensitive)
    if sensitive:
        flags.append("Removing one exposure materially changes the correlation.")


def _scene(catalog, image, ca, im, inside, metrics, flags):
    close = False
    for curve, idx, key, label, threshold in (
        (catalog, ca, "nn_arcsec", "catalog_min_neighbor_arcsec", 0.33),
        (image, im, "nearest_px", "image_min_neighbor_px", 3.0),
    ):
        if key in curve.extras:
            near = _extra(curve, key, idx)
            if np.isfinite(near).any():
                metrics[label] = float(np.min(near[np.isfinite(near)]))
                close |= metrics[label] < threshold
    if "blend_fraction" in image.extras:
        blends = _extra(image, "blend_fraction", im)
        if np.isfinite(blends).any():
            metrics["image_max_blend_fraction"] = float(
                np.max(blends[np.isfinite(blends)])
            )
            close |= metrics["image_max_blend_fraction"] >= 0.1
    if close:
        flags.append(
            "Nearby or blended light can change the measured depth and host assignment."
        )
    if all(
        key in curve.extras for key in ("x_px", "y_px") for curve in (catalog, image)
    ):
        offset = np.hypot(
            *(
                _extra(catalog, key, ca) - _extra(image, key, im)
                for key in ("x_px", "y_px")
            )
        )
        if np.isfinite(offset).any():
            metrics["median_position_difference_px"] = float(
                np.median(offset[np.isfinite(offset)])
            )
            if metrics["median_position_difference_px"] > 0.5:
                flags.append(
                    "Catalog centroids and forced positions differ by over half a pixel."
                )
    if "core_dq" in image.extras:
        flagged = _extra(image, "core_dq", im) != 0
        metrics["image_flagged_cores"] = int(flagged.sum())
        if np.any(flagged & inside):
            flags.append(
                "Flagged core pixels contribute to the event. Repeat with strict masking."
            )
    return close


@dataclass(frozen=True)
class _Estimate:
    depth: float
    error: float
    deleted: np.ndarray
    deleted_error: np.ndarray

    @property
    def deleted_snr(self):
        return self.deleted / self.deleted_error


def _contrast(y, errors, design):
    """Weighted fit with frozen weights and analytic deletion diagnostics."""
    # Cap leverage from a single unusually small quoted error.
    noise = np.maximum(errors, 0.25 * np.median(errors))
    matrix = design / noise[:, None]
    if np.linalg.cond(matrix) > 1e7:
        return None
    inverse = np.linalg.pinv(matrix)
    beta = inverse @ (y / noise)
    if beta[0] <= 0:
        return None
    residual = (y - design @ beta) / noise
    inflation = max(1.0, 1.4826 * np.median(abs(residual - np.median(residual))))
    depth = beta[-1] / beta[0]
    gradient = (inverse[-1] - depth * inverse[0]) / beta[0]
    error = inflation * np.linalg.norm(gradient)
    if not np.isfinite([depth, error]).all() or error <= 0:
        return None
    leverage = np.sum(matrix * inverse.T, axis=1)
    stable = (1 - leverage) > 1e-8
    # Sherman-Morrison downdate of both coefficients and covariance.
    # Freeze the noise inflation so a deleted outlier cannot make the
    # remaining points appear more precise simply by reducing scatter.
    deleted = np.zeros(len(y))
    deleted_error = np.full(len(y), np.inf)
    leave = beta[:, None] - inverse[:, stable] * (
        residual[stable] / (1 - leverage[stable])
    )
    valid = leave[0] > 0
    idx = np.flatnonzero(stable)[valid]
    deleted[idx] = leave[-1, valid] / leave[0, valid]
    jac = np.zeros((len(beta), len(idx)))
    jac[0] = -deleted[idx] / leave[0, valid]
    jac[-1] = 1 / leave[0, valid]
    variance = np.sum(jac * ((inverse @ inverse.T) @ jac), axis=0)
    variance += np.sum(jac * inverse[:, idx], axis=0) ** 2 / (1 - leverage[idx])
    deleted_error[idx] = np.sqrt(np.maximum(variance, 0)) * inflation
    return _Estimate(float(depth), float(error), deleted, deleted_error)


def _combine(estimates):
    """Combine supported crossings and propagate every single-exposure deletion."""
    if len(estimates) == 1:
        return estimates[0]
    depth = np.array([v.depth for v in estimates])
    err = np.array([v.error for v in estimates])
    weights = (err.min() / err) ** 2
    total = weights.sum()
    average = float(weights @ depth / total)
    inflation = max(
        1.0, np.linalg.norm((depth - average) / err) / math.sqrt(len(err) - 1)
    )
    numerator, denominator = [], []
    for weight, item in zip(weights, estimates):
        # Rank-deficient deletions have infinite error and zero weight.
        replacement = (err.min() / item.deleted_error) ** 2
        numerator.append(
            total * average - weight * item.depth + replacement * item.deleted
        )
        denominator.append(total - weight + replacement)
    denom = np.concatenate(denominator)
    supported = denom > 1e-12
    dropped = np.divide(
        np.concatenate(numerator), denom, out=np.zeros_like(denom), where=supported
    )
    noise = err.min() * inflation
    dropped_error = np.divide(
        noise, np.sqrt(denom), out=np.full_like(denom, np.inf), where=supported
    )
    return _Estimate(average, noise / np.sqrt(total), dropped, dropped_error)


def _lens_shape(signal, delta, seconds, samples):
    """Fixed single-lens shape over observed times only, even on a partial event."""
    te, u0, rho = (_number(signal.get(k)) for k in ("t_e_days", "u0", "rho"))
    if (
        te is None
        or te <= 0
        or u0 is None
        or (u0 == 0 and rho is None)
        or (rho is not None and rho <= 0)
        or len(delta) < 4
    ):
        return None
    profile = single_excess(delta, seconds / _DAY, u0, te, rho)
    amplitude = np.ptp(profile)
    if not np.isfinite(amplitude) or amplitude <= 1e-15:
        return None
    # A nonnegative constant blend can only dilute fractional variation
    # relative to an unblended source at the same frozen lens geometry.
    unblended = amplitude / (1.0 + profile.min())
    profile = (profile - profile.min()) / amplitude
    design = np.column_stack([np.ones_like(delta), profile])
    result = {
        "profile": "frozen_single_lens",
        "normalization": "sampled_range",
        "sampled_excess_range": amplitude,
        "max_unblended_fractional_change": unblended,
        "geometry_tension": False,
    }
    for label, (flux, error) in zip(("catalog", "image"), samples):
        fit = _contrast(flux, error, design)
        if fit is not None:
            result[label] = {
                "fractional_change": fit.depth,
                "error": fit.error,
                "snr": fit.depth / fit.error,
                "min_leave_one_out_snr": np.min(fit.deleted_snr),
            }
            if fit.depth - 3 * fit.error > unblended:
                result["geometry_tension"] = True
    return result


def _window(signal, kind, times, seconds):
    epoch = _number(signal.get("epoch"))
    width = _number(signal.get("duration_hours"))
    period = _number(signal.get("period_days"))
    if epoch is None or width is None or width <= 0:
        raise _Mismatch("The frozen signal needs a finite epoch and positive duration.")
    width /= 24
    if width <= 0:
        raise _Mismatch("The frozen duration is below numerical resolution.")
    delta = times - epoch
    cycle = np.zeros(len(times))
    if kind == "transit":
        if period is None or period <= width:
            raise _Mismatch(
                "A periodic transit needs a period longer than its duration."
            )
        cycle = np.rint(delta / period)
        delta = delta - cycle * period
    elif signal.get("period_days") is not None:
        raise _Mismatch("Unexpected period for a single excursion.")
    integration = seconds / _DAY
    center = np.abs(delta)
    occupancy = np.clip(
        (0.5 * (width + integration) - center) / integration,
        0,
        np.minimum(1.0, width / integration),
    )
    inside = occupancy >= 0.5
    if kind in _LENSES:
        for key in ("t_e_days", "rho", "u0"):
            if signal.get(key) is None:
                continue
            value = _number(signal[key])
            if value is None or (key != "u0" and value <= 0):
                raise _Mismatch(f"Invalid frozen lens parameter {key}.")
        if _number(signal.get("u0")) == 0 and signal.get("rho") is None:
            raise _Mismatch("A central lens crossing needs a finite source radius.")
        te = _number(signal.get("t_e_days")) or 0
        inner = max(2 * width, 2 * te)
        outer = max(6 * width, 5 * te)
    else:
        inner, outer = 0.75 * width, 4 * width
    baseline = (center >= inner + 0.5 * integration) & (center <= outer)
    # Avoid baseline-only cycles separated from the event by data gaps.
    baseline &= np.isin(cycle, cycle[inside])
    return cycle, delta, inside, baseline, occupancy, outer


def compare_photometry(
    catalog_curve: LightCurve, image_curve: LightCurve, signal: dict
) -> dict:
    """Test the requested event on matched observations, without a new search."""
    catalog, image = catalog_curve, image_curve
    metrics = {
        k: None
        for k in (
            "pearson_r",
            "spearman_r",
            "correlation_without_most_influential",
            "normalized_rms_difference",
            "median_abs_difference",
            "catalog_depth_error",
            "image_depth_error",
            "catalog_min_leave_one_out_snr",
            "image_min_leave_one_out_snr",
            "max_time_delta_s",
            "separation_arcsec",
            "lens_shape",
        )
    }
    metrics["supported_events"] = 0
    provenance = {
        "method": "roman_paired_v1",
        "same_photons": None,
        "independent_confirmation": False,
    }
    flags = [
        "Matched extractions use the same photons. Agreement cannot independently confirm a planet."
    ]
    result = {
        "status": "inconclusive",
        "reason": "",
        "flags": flags,
        "shared_count": 0,
        "paired_count": 0,
        "in_count": 0,
        "baseline_count": 0,
        "catalog_depth": None,
        "image_depth": None,
        "catalog_snr": None,
        "image_snr": None,
        "metrics": metrics,
        "provenance": provenance,
    }

    def finish(reason, status="inconclusive"):
        result.update(status=status, reason=reason)
        return json_safe(result)

    try:
        kind = signal.get("kind") if isinstance(signal, dict) else None
        if not isinstance(kind, str) or kind not in _LENSES | {"transit", "single_dip"}:
            raise _Mismatch("Unsupported frozen signal type.")
        ca, im, a, b = _pairs(catalog, image, signal, result)
        if not len(ca):
            return finish("No simultaneous valid measurements remain after masking.")
        times = catalog.time[ca]
        seconds = catalog.exposure_s[ca]
        cycle, delta, inside, baseline, occupancy, outer = _window(
            signal, kind, times, seconds
        )
        close = _scene(catalog, image, ca, im, inside, metrics, flags)
    except _Mismatch as exc:
        return finish(str(exc), "incompatible")
    bright = kind in _LENSES
    provenance.update(
        kind=kind,
        epoch=_number(signal["epoch"]),
        period_days=_number(signal.get("period_days")),
        duration_hours=_number(signal["duration_hours"]),
        direction="brightening" if bright else "dip",
        sampling="frozen_epoch",
        normalization="paired_medians",
    )
    result.update(in_count=int(inside.sum()), baseline_count=int(baseline.sum()))
    metrics["paired_span_hours"] = float(np.ptp(times) * 24)
    if bright:
        for key in ("u0", "t_e_days", "rho"):
            provenance[key] = _number(signal.get(key))
    medians = np.median(a), np.median(b)
    if min(medians) <= 0:
        return finish("A positive flux scale could not be measured in both reductions.")
    samples = [
        (a / medians[0], catalog.error[ca] / medians[0]),
        (b / medians[1], image.error[im] / medians[1]),
    ]
    _variations(samples[0][0], samples[1][0], catalog.exposure_id[ca], metrics, flags)
    if bright:
        metrics["lens_shape"] = _lens_shape(signal, delta, seconds, samples)
        if (metrics["lens_shape"] or {}).get("geometry_tension"):
            flags.append(
                "Variation exceeds the unblended single-lens limit at the frozen geometry. Treat the shape fit as descriptive."
            )
    if not inside.any():
        return finish("No paired integration covers the frozen event window.")
    if not baseline.any():
        return finish(
            "No paired local baseline outside the frozen event. Fractional depth is unmeasured."
        )
    fits = [[], []]
    supported = 0
    for crossing in np.unique(cycle[inside]):
        window = cycle == crossing
        controls = baseline & window
        if (controls & (delta < 0)).sum() < 2 or (controls & (delta > 0)).sum() < 2:
            continue
        selected = (inside | baseline) & window
        response = inside[selected].astype(float) if bright else -occupancy[selected]
        design = np.column_stack(
            [np.ones(selected.sum()), delta[selected] / outer, response]
        )
        pair = [_contrast(y[selected], e[selected], design) for y, e in samples]
        if all(estimate is not None for estimate in pair):
            supported += np.count_nonzero(inside & window)
            for bucket, item in zip(fits, pair):
                bucket.append(item)
    metrics.update(supported_events=len(fits[0]), supported_in_count=int(supported))
    if not fits[0]:
        return finish(
            "Need at least two local reference points on each side of the same event."
        )
    cat, img = (_combine(estimates) for estimates in fits)
    for label, item in (("catalog", cat), ("image", img)):
        result[label + "_depth"] = item.depth
        result[label + "_snr"] = item.depth / item.error
        metrics[label + "_depth_error"] = item.error
        metrics[label + "_min_leave_one_out_snr"] = np.min(item.deleted_snr)
    # Sum of standard errors bounds the unknown error on the contrast for
    # any covariance. No independence assumption or joint significance.
    separation = abs(cat.depth - img.depth) / (cat.error + img.error)
    deleted = np.abs(cat.deleted - img.deleted) / (
        cat.deleted_error + img.deleted_error
    )
    metrics["depth_difference_over_error_sum"] = separation
    metrics["min_leave_one_out_depth_difference_over_error_sum"] = np.min(deleted)
    if supported < 3 or (kind == "transit" and len(fits[0]) < 2):
        return finish(
            "Too few event points or repeated crossings for a stable comparison."
        )
    if (metrics.get("median_position_difference_px") or 0) > 0.5:
        return finish("The host association differs between the two reductions.")
    unstable = any(
        abs(item.depth) >= 3 * item.error
        and np.min(np.sign(item.depth) * item.deleted_snr) < 2
        for item in (cat, img)
    )
    if unstable or (separation >= 3 and np.min(deleted) < 2):
        flags.append(
            "A single exposure can remove support for the event or the discrepancy."
        )
        return finish("The event comparison is sensitive to one exposure.")
    if max(result["catalog_snr"], result["image_snr"]) < 3:
        return finish("The event is weak on the simultaneous valid subset.")
    if separation >= 3:
        return finish(
            "The fractional event amplitudes differ between reductions.", "discrepant"
        )
    if min(result["catalog_snr"], result["image_snr"]) < 3:
        return finish("One reduction cannot resolve the excursion on shared exposures.")
    if (metrics["lens_shape"] or {}).get("geometry_tension"):
        return finish(
            "The frozen lens geometry cannot explain the observed variation with nonnegative blending."
        )
    if close and (metrics.get("image_max_blend_fraction") or 0) >= 0.3:
        return finish("Substantial modeled blending prevents source attribution.")
    return finish(
        "Both reductions support the frozen excursion on shared exposures.",
        "consistent",
    )
