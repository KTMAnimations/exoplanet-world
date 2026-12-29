"""Conditional photocenter of variability in a partially sampled brightening."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np

from .lens_physics import single_excess
from .models import LightCurve, json_safe
from .photometry_cache import (
    FramePhotometry,
    RADIUS,
    read_measurement,
    read_stamp,
    source_identity,
)
from .photometry_difference import (
    _locate,
    _pair_image,
    _phase,
    _prepare,
    _stack,
    localize,
)

_DAY = 86400.0
_MIN_PAIRS = 4
_MAX_PAIRS = 32
_LIMIT = (
    "Conditional on the fitted time profile. Both samples may be magnified. "
    "This comparison supplies neither a baseline nor an independent detection. "
    "Blends and instrumental changes remain possible."
)


class _Unavailable(ValueError):
    pass


def _value(signal, key):
    value = signal.get(key)
    if (
        value is None
        or isinstance(value, (bool, np.bool_))
        or not np.isfinite(float(value))
    ):
        raise _Unavailable(f"The fitted profile lacks a valid {key}.")
    return float(value)


def _choose(curve, signal, result):
    """Rank only model predictions at valid epochs. Never rank target flux."""
    if (
        signal.get("kind") not in {"microlensing", "short_lens"}
        or signal.get("period_days") is not None
    ):
        raise _Unavailable(
            "This comparison applies only to a single lens-shaped brightening."
        )
    if signal.get("stage") not in {None, "partial", "rising", "falling"}:
        raise _Unavailable(
            "The fitted event is outside the incomplete-coverage stages."
        )
    if signal.get("source_id", curve.source_id) != curve.source_id:
        raise _Unavailable("The signal and image curve have different source IDs.")
    if signal.get("time_system", curve.time_system) != curve.time_system:
        raise _Unavailable("The signal and image curve use different time systems.")
    if curve.exposure_id is None or len(set(curve.exposure_id)) != len(curve.time):
        raise _Unavailable("Unique exposure identifiers are required.")
    band = signal.get("primary_band") or signal.get("band")
    if not band and len(np.unique(curve.band)) == 1:
        band = str(curve.band[0])
    if not band or band not in curve.band:
        raise _Unavailable("The fitted filter is unavailable or ambiguous.")
    epoch = _value(signal, "epoch")
    te = _value(signal, "t_e_days")
    width = _value(signal, "duration_hours") / 24.0
    u0 = abs(_value(signal, "u0"))
    rho = _value(signal, "rho") if signal.get("rho") is not None else None
    if (
        te <= 0
        or width <= 0
        or (rho is not None and rho <= 0)
        or (u0 == 0 and rho is None)
    ):
        raise _Unavailable(
            "Invalid event duration, lens timescale, impact parameter or source radius."
        )
    fit = signal.get("single_lens") or {}
    phot = (fit.get("bands") or {}).get(band) or {}
    if phot.get("source_flux") is not None and _value(phot, "source_flux") <= 0:
        raise _Unavailable(
            "The frozen model does not predict positive source brightening."
        )
    if fit.get("at_bound") or (signal.get("vetting") or {}).get("weak_geometry"):
        result["warnings"].append(
            "The fitted geometry is weakly constrained. Selection uses the profile shape only."
        )
    if (phot.get("blend_flux") or 0) < 0 or (
        phot.get("baseline_flux") is not None and phot["baseline_flux"] <= 0
    ):
        result["warnings"].append(
            "The lens fit has negative blended light or a nonpositive baseline. Its flux decomposition is unreliable."
        )

    good = np.flatnonzero(curve.valid & (curve.band == band))
    times = curve.time[good]
    seconds = curve.exposure_s[good]
    dt = times - epoch
    reference = abs(dt) > max(width, 2 * te)
    near = abs(dt) <= 0.5 * width
    selection = result["selection"]
    selection.update(
        source_id=curve.source_id,
        filter=band,
        time_system=curve.time_system,
        epoch=epoch,
        duration_hours=24 * width,
        t_e_days=te,
        u0=u0,
        rho=rho,
        valid_count=len(good),
        reference_count=int(reference.sum()),
        near_count=int(near.sum()),
    )
    if reference.any():
        raise _Unavailable(
            "Standard reference epochs are available. Use the primary image comparison."
        )
    if len(good) < 3 * _MIN_PAIRS or near.sum() < _MIN_PAIRS:
        raise _Unavailable(
            "Need at least twelve valid epochs, including four within the fitted half-maximum window."
        )
    if np.any(np.diff(times) * _DAY + 0.01 < 0.5 * (seconds[1:] + seconds[:-1])):
        raise _Unavailable(
            "Overlapping integrations cannot supply distinct temporal samples."
        )
    excess = single_excess(dt, seconds / _DAY, u0, te, rho)
    peak = float(single_excess(0.0, 0.0, u0, te, rho))
    if not np.isfinite(peak) or peak <= 0 or not np.isfinite(excess).all():
        raise _Unavailable("The fitted shape has no finite positive peak.")
    profile = excess / peak
    # Discard the middle third. Capping a large sample must not concentrate
    # every image at one edge of its tail, so subsample uniformly in rank.
    order = np.argsort(profile, kind="stable")
    n = len(order) // 3
    ranks = np.linspace(0, n - 1, min(n, _MAX_PAIRS), dtype=int)
    lo, hi = order[:n][ranks], order[-n:][ranks]
    gap = float(np.min(profile[hi]) - np.max(profile[lo]))
    contrast = float(np.median(profile[hi]) - np.median(profile[lo]))
    selection.update(
        contrast_over_peak_excess=contrast,
        gap_over_peak_excess=gap,
        median_bright_over_peak_excess=np.median(profile[hi]),
        median_faint_over_peak_excess=np.median(profile[lo]),
    )
    if gap < 0.05 or contrast < 0.10:
        raise _Unavailable(
            "The predicted bright and faint samples have too little temporal contrast."
        )
    bright, faint = good[hi], good[lo]
    result.update(bright_count=len(bright), faint_count=len(faint))
    return bright, faint, dict(zip(curve.exposure_id[good], profile))


def _check_frames(measurements, curve, selected):
    """Validate the actual stamp association before computing or saving images."""
    lookup = {curve.exposure_id[i]: i for i in selected}
    identities = source_identity(curve.source)
    stats = {}
    stamps = {}
    for item in measurements:
        frame = read_measurement(item)
        key = frame.exposure_id
        if key not in lookup:
            continue
        i = lookup[key]
        target = np.flatnonzero(frame.source_ids == curve.source_id)
        if len(target) != 1 or frame.rows["identity"][target].tobytes() != identities:
            raise _Unavailable(
                "The cached source coordinates or identity disagree with the image curve."
            )
        row = frame.rows[target[0]]
        if curve.time_system == "BJD_TDB":
            time = row["bjd_tdb"]
        elif curve.time_system == "MJD_UTC":
            time = frame.mid_mjd_utc
        else:
            raise _Unavailable(
                "The image time system cannot be verified against the cached exposures."
            )
        if (
            frame.filter != curve.band[i]
            or not np.isfinite(time)
            or abs(time - curve.time[i]) * _DAY > 0.5
            or abs(frame.exposure_s - curve.exposure_s[i]) > 0.05
        ):
            raise _Unavailable(
                "The cached filter, time or duration disagrees with the image curve."
            )
        stats[key] = row.copy()
        stamps[key] = (item, int(target[0]), i)
    if len(stats) != len(lookup):
        raise _Unavailable(
            "Some preselected exposures are missing from the image cache."
        )
    return stats, stamps


def _check_support(result, stats, profile):
    pairs = result.get("pairs", [])
    if not pairs:
        return
    rows = [stats[key] for pair in pairs for key in pair]
    contrast = [profile[a] - profile[b] for a, b in pairs]
    diagnostics = result["diagnostics"]
    diagnostics.update(
        core_dq_bits=int(np.bitwise_or.reduce([row["core_dq"] for row in rows])),
        min_paired_contrast_over_peak_excess=min(contrast),
        median_paired_contrast_over_peak_excess=np.median(contrast),
        flagged_bright_cores=sum(bool(stats[a]["core_dq"]) for a, _ in pairs),
        flagged_faint_cores=sum(bool(stats[b]["core_dq"]) for _, b in pairs),
    )
    for key, label, reduce in (
        ("masked_fraction", "max_masked_fraction", np.max),
        ("information_fraction", "min_information_fraction", np.min),
        ("nearest_px", "min_neighbor_distance_px", np.min),
        ("blend_fraction", "max_blend_fraction", np.max),
    ):
        values = np.array([row[key] for row in rows])
        if np.isfinite(values).any():
            diagnostics[label] = reduce(values[np.isfinite(values)])
    if (
        diagnostics.get("min_neighbor_distance_px", np.inf) < 3
        or diagnostics.get("max_blend_fraction", 0) > 0.1
    ):
        result["warnings"].append(
            "A close neighbor or modeled blend complicates assignment of the changing light."
        )
    if (result.get("reduced_chi2") or 0) > 3:
        result["warnings"].append(
            "Large spatial residuals remain after the single-source difference fit."
        )
    if len(pairs) < _MIN_PAIRS:
        raise _Unavailable(
            "Fewer than four disjoint pairs retained usable pixels in one detector and orientation."
        )
    if np.median(contrast) < 0.10:
        raise _Unavailable("The surviving image pairs have too little model contrast.")
    if result["status"] == "unresolved":
        return
    strengths = np.asarray(result.get("pair_snr", []), dtype=float)
    positive = np.maximum(strengths[np.isfinite(strengths)], 0)
    support = int((positive >= 1.0).sum())
    share = float(positive.max() / positive.sum()) if positive.sum() else 1.0
    diagnostics.update(supporting_pairs=support, strongest_pair_fraction=share)
    if support < max(3, int(np.ceil(len(pairs) * 2 / 3))) or share > 0.60:
        raise _Unavailable(
            "Too few separate image pairs support the fitted change, or one pair dominates."
        )


def _deletions(result, curve, stats, stamps):
    """Refit exactly the original pairs, freezing calibration and registration."""
    if result["status"] == "unresolved":
        return
    if not {"ensemble_scale", "ensemble_relative_error"}.issubset(curve.extras):
        result["warnings"].append(
            "Saved throughput metadata are missing. Pair deletion sensitivity is unknown."
        )
        return

    def prepare(key):
        item, index, i = stamps[key]
        scale = curve.extras["ensemble_scale"][i]
        relative_error = curve.extras["ensemble_relative_error"][i]
        stamp = read_stamp(item, index)
        if (
            stamp is None
            or not np.isfinite([scale, relative_error]).all()
            or scale <= 0
            or relative_error < 0
        ):
            raise _Unavailable(
                "The selected stamps or their photometric calibration could not be verified."
            )
        return _prepare(stamp, stats[key], scale), relative_error

    images = []
    for bright, faint in result["pairs"]:
        a, ea = prepare(bright)
        b, eb = prepare(faint)
        phase = _phase(stats[bright]) + _phase(stats[faint])
        images.append(_pair_image(a, b, phase, 1.0, (ea, eb)))

    ix = RADIUS + round(result["dx_px"])
    iy = RADIUS + round(result["dy_px"])
    covered = sum(bool(pair[3][iy, ix]) for pair in images)
    result["diagnostics"]["unmasked_peak_pairs"] = covered
    # A PSF covers several pixels. Test sensitivity to the fitted peak
    # pixel directly, including when most pairs only supply the wings.
    sparse = covered < max(3, np.ceil(len(images) / 2))
    if sparse:
        result["warnings"].append(
            f"Only {covered} of {len(images)} pairs retain the fitted peak pixel after PSF matching."
        )

    def fit(sample, omit_peak=False):
        diff, _, error, template, area = _stack(sample)
        if omit_peak:
            error[iy, ix] = np.nan
        return _locate(diff, error, template, area, result["registration_floor_px"])

    # The curve and localize() can come from different calibrations if
    # callers pass only a subset of the original frame inventory.
    keys = ("dx_px", "dy_px", "snr")
    full = fit(images)
    if not all(
        np.isclose(result[key], full.get(key, np.nan), rtol=1e-5, atol=1e-6)
        for key in keys
    ):
        raise _Unavailable(
            "The saved image calibration does not reproduce the fitted position."
        )
    without = fit(images, omit_peak=True)
    without_status = without.get("status", "unresolved")
    result["diagnostics"]["without_peak_pixel"] = {
        "status": without_status,
        "offset_px": without.get("offset_px"),
        "snr": without.get("snr"),
    }
    deleted = [fit(images[:i] + images[i + 1 :]) for i in range(len(images))]
    statuses = [item.get("status", "unresolved") for item in deleted]
    same = statuses.count(result["status"])
    opposite = len(statuses) - same - statuses.count("unresolved")
    resolved = [item for item in deleted if "offset_px" in item]
    result["diagnostics"]["leave_one_pair_out"] = {
        "tested": len(deleted),
        "same_status": same,
        "conflicting": opposite,
        "unresolved": statuses.count("unresolved"),
        "min_snr": min((item["snr"] for item in resolved), default=None),
        "max_offset_px": max((item["offset_px"] for item in resolved), default=None),
        "max_shift_px": max(
            (
                np.hypot(
                    item["dx_px"] - result["dx_px"], item["dy_px"] - result["dy_px"]
                )
                for item in resolved
            ),
            default=None,
        ),
    }
    if without_status != result["status"]:
        result["warnings"].append("Omitting the peak pixel changes the classification.")
        if sparse or without_status != "unresolved":
            raise _Unavailable(
                "The fitted location depends on a single or poorly supported pixel."
            )
    shift = result["diagnostics"]["leave_one_pair_out"]["max_shift_px"]
    if shift and shift > max(0.3, 3 * result["offset_error_px"]):
        result["warnings"].append(
            "One pair substantially shifts the fitted photocenter. Treat the formal position error with caution."
        )
    if same < len(deleted):
        result["warnings"].append(
            f"Only {same} of {len(deleted)} pair deletions preserve the fitted position classification."
        )
    if opposite or same <= len(deleted) / 2:
        raise _Unavailable(
            "The inferred position is unstable when one exposure pair is omitted."
        )


def localize_change(
    measurements: Sequence[FramePhotometry | Path],
    curve: LightCurve,
    signal: dict,
    *,
    save_to: Path | None = None,
) -> dict:
    """Supplement an unresolved primary localization without changing its verdict.

    The optional stamp's reference is a lower predicted state of the same
    event. Supply a separate path from any primary difference image.
    """
    result = {
        "status": "unresolved",
        "reason": "",
        "conditional": True,
        "independent_detection": False,
        "reference_role": "predicted_fainter_state",
        "baseline_measured": False,
        "method": "paired_psf_cross_convolution",
        "selection": {"method": "frozen_single_lens_thirds"},
        "diagnostics": {},
        "warnings": [_LIMIT],
        "pair_count": 0,
        "bright_count": 0,
        "faint_count": 0,
        "offset_px": None,
        "offset_error_px": None,
        "dx_px": None,
        "dy_px": None,
        "snr": None,
    }
    try:
        bright, faint, profile = _choose(curve, signal, result)
        stats, stamps = _check_frames(
            measurements, curve, np.concatenate([bright, faint])
        )
        stamp = localize(
            measurements,
            curve.source_id,
            curve.exposure_id[bright].tolist(),
            curve.exposure_id[faint].tolist(),
            brightening=True,
            save_to=save_to,
        )
        result["warnings"].extend(stamp.pop("warnings"))
        result.update(stamp)
        _check_support(result, stats, profile)
        _deletions(result, curve, stats, stamps)
    except _Unavailable as exc:
        result.update(status="unresolved", reason=str(exc))
    except (
        ArithmeticError,
        AttributeError,
        KeyError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
        np.linalg.LinAlgError,
    ):
        result.update(
            status="unresolved",
            reason="Could not verify the frozen model or compare the selected image stamps.",
        )
    return json_safe(result)
