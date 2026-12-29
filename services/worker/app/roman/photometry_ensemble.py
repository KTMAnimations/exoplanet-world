"""Light curves with independent comparison-star throughput estimates."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from .models import LightCurve, Source
from .photometry_cache import (
    FramePhotometry,
    Quality,
    read_measurement,
    source_identity,
)


def _median(values, axis=0):
    return np.ma.median(np.ma.masked_invalid(values), axis=axis).filled(np.nan)


def _leave_one_out(values):
    """Exact row medians with each column removed in turn. NaNs are absent."""
    good = np.isfinite(values)
    ordered = np.argsort(values, axis=1, kind="stable")
    sorted_values = np.take_along_axis(values, ordered, axis=1)
    ranks = np.argsort(ordered, axis=1)
    counts = good.sum(axis=1, keepdims=True) - good.astype(int)

    def select(k):
        index = k + (good & (ranks <= k))
        return np.take_along_axis(
            sorted_values, np.clip(index, 0, values.shape[1] - 1), axis=1
        )

    median = (select((counts - 1) // 2) + select(counts // 2)) / 2
    return np.where(counts > 0, median, np.nan), counts


def _spatial(rows, log_ratios):
    """Cross-fit a low-order detector and pixel-phase correction.

    Separate training, validation and prediction stars for every exposure.
    Keep a prediction only if it reduces held-out median absolute scatter.
    Never fit the event time series against its own centroids.
    """
    adjustment = np.zeros(log_ratios.shape)
    uncertainty = np.zeros_like(adjustment)
    if len(rows) < 4 or rows.shape[1] < 180:
        return adjustment, uncertainty
    # Hash assignments persist across frame order and source permutations.
    fold = rows["identity"][0].copy().view("u1").reshape(rows.shape[1], -1)[:, 0] % 4
    for j, star in enumerate(rows):
        y = log_ratios[j]
        x_pos, y_pos = star["x"], star["y"]
        phase_x, phase_y = 2 * np.pi * x_pos, 2 * np.pi * y_pos
        features = np.column_stack(
            [
                x_pos / 2044,
                y_pos / 2044,
                np.sin(phase_x),
                np.cos(phase_x),
                np.sin(phase_y),
                np.cos(phase_y),
            ]
        )
        ok = np.isfinite(features).all(axis=1)
        eligible = np.isfinite(y) & ok
        if eligible.sum() < 160:
            continue
        for k in range(4):
            predict = (fold == k) & ok
            check = eligible & (fold == (k + 1) % 4)
            train = eligible & ~predict & ~check
            if check.sum() < 30 or train.sum() < 70 or not predict.any():
                continue
            centered = features - features[train].mean(axis=0)
            a = centered[train]
            if np.linalg.cond(a) > 100:
                continue
            offset = np.median(y[train])
            b = y[train] - offset
            noise = max(np.median(abs(b)) * 1.4826, 1e-10)
            # Huber IRLS with a small ridge to limit extrapolation.
            weights = np.ones_like(b)
            for _ in range(3):
                normal = (a.T * weights) @ a + np.eye(a.shape[1])
                coef = np.linalg.solve(normal, (a.T * weights) @ b)
                delta = b - a @ coef
                noise = max(np.median(abs(delta)) * 1.4826, 1e-10)
                weights = 1.0 / np.maximum(abs(delta) / (2 * noise), 1.0)
            baseline = y[check] - offset
            estimate = centered[check] @ coef
            if np.median(abs(baseline - estimate)) >= 0.9 * np.median(abs(baseline)):
                continue
            output = centered[predict]
            effect = output @ coef
            # Suppress unstable fits far outside the comparison-star hull.
            leverage = np.sum(
                (output @ np.linalg.pinv(normal, hermitian=True)) * output, axis=1
            )
            use = (leverage < 0.25) & (abs(effect) < 0.08)
            adjustment[j, predict] = np.where(use, effect, 0.0)
            uncertainty[j, predict] = np.where(
                use, noise * np.sqrt(np.maximum(leverage, 0.0)), 0.0
            )
    return adjustment, uncertainty


def _choose_scene_aperture(rows):
    """One estimator per source and detector/filter, with no event fitting.

    An aperture is less sensitive to phase-dependent PSF errors when sky
    structure dominates the delivered errors. Close blends still require
    the fitted profile. Never alternate estimators when the field dithers.
    """
    good = rows["quality"] == 0
    supported = good.sum(axis=0) >= 4
    structured = _median(np.where(good, rows["confusion_ratio"], np.nan)) > 3.0
    clean = (rows["nearest_px"] >= 2.8) & (rows["blend_fraction"] < 0.1)
    available = (
        np.isfinite(rows["scene_flux"])
        & np.isfinite(rows["scene_error"])
        & (rows["scene_error"] > 0)
    )
    return supported & structured & np.all(~good | (clean & available), axis=0)


def _calibrate(rows):
    """One detector and band only. No smoothing of the target time series."""
    use_aperture = _choose_scene_aperture(rows)
    flux = np.where(use_aperture, rows["scene_flux"], rows["flux"])
    err = np.where(use_aperture, rows["scene_error"], rows["error"])
    quality = rows["quality"] == 0
    high = quality & np.isfinite(flux) & np.isfinite(err) & (err > 0) & (flux > 5 * err)
    high &= rows["blend_fraction"] < 0.15
    with np.errstate(divide="ignore", invalid="ignore"):
        logs = np.where(high, np.log(flux), np.nan)
        formal = np.where(high, err / flux, np.nan)
    ratios = logs - _median(logs)
    ensemble = _median(ratios, axis=1)
    deviations = ratios - ensemble[:, None]
    scatter = 1.4826 * _median(abs(deviations - _median(deviations)))
    # Compare the intrinsic scatter after allowing for per-star measurement
    # noise. Isolated transits do not set this variability threshold.
    expected = _median(formal)
    excess = np.sqrt(np.maximum(scatter**2 - expected**2, 0.0))
    support = high.sum(axis=0) >= max(2, np.ceil(len(rows) * 0.45))
    stable = support & np.isfinite(excess)
    if stable.sum() > 5:
        floor = np.median(excess[stable])
        stable &= excess <= np.maximum(3 * floor, 2 * expected)
    masked = np.where(stable, ratios, np.nan)
    log_scale, count = _leave_one_out(masked)
    spatial, spatial_error = _spatial(rows, masked)
    scale = np.where(count >= 3, np.exp(log_scale + spatial), 1.0)
    # The median of iid Gaussian measurements has SE sqrt(pi/2N)*sigma.
    # Retain the empirical dispersion when larger than the formal floor.
    scatter, _ = _leave_one_out(abs(masked - _median(masked, axis=1)[:, None]))
    expected, _ = _leave_one_out(np.where(stable, formal, np.nan))
    scale_err = np.maximum(scatter * 1.4826, expected) * np.sqrt(
        np.pi / (2 * np.maximum(count, 1))
    )
    scale_err = np.where(count >= 3, np.hypot(scale_err, spatial_error), 0.0)
    direct = flux / scale
    error = np.hypot(err / scale, direct * scale_err)
    reference = _median(np.where(quality, direct, np.nan))
    return direct, error, reference, scale, scale_err, count, spatial, use_aperture


def _index_frames(measurements):
    if not measurements:
        raise ValueError("At least one WFI measurement is required.")
    frames = [read_measurement(item) for item in measurements]
    if len({f.exposure_id for f in frames}) != len(frames):
        raise ValueError("Repeated exposure ID. Select one revision per exposure.")
    if len({f.unit for f in frames}) > 1:
        raise ValueError("Cannot combine photometry in different units.")
    reference = frames[0].source_ids
    rows = np.empty((len(frames), len(reference)), dtype=frames[0].rows.dtype)
    for i, f in enumerate(frames):
        if np.array_equal(f.source_ids, reference):
            rows[i] = f.rows
        else:
            idx = {name: j for j, name in enumerate(f.source_ids)}
            if idx.keys() != set(reference):
                raise ValueError("Photometry cache contains a different source roster.")
            rows[i] = f.rows[[idx[name] for name in reference]]
        if not np.array_equal(rows[i]["identity"], rows[0]["identity"]):
            raise ValueError(
                "A source changed position or proper motion between cached frames."
            )
    return frames, rows


def _groups(frames):
    grouped = {}
    for i, f in enumerate(frames):
        grouped.setdefault((f.detector, f.filter), []).append(i)
    return grouped


def _detector_number(name):
    match = re.fullmatch(r"(?:WFI|SCA)?(\d{1,2})", name)
    return int(match.group(1)) if match else -1


def build_curves(
    measurements: Sequence[FramePhotometry | Path], sources: Sequence[Source]
) -> list[LightCurve]:
    """Construct signed direct photometry and preserve independent diagnostics."""
    frames, rows = _index_frames(measurements)
    index = {sid: i for i, sid in enumerate(frames[0].source_ids)}
    if len({s.source_id for s in sources}) != len(sources):
        raise ValueError("Source IDs must be unique.")
    direct, err, reference, scale, scale_err, count, spatial = [
        np.empty(rows.shape) for _ in range(7)
    ]
    use_aperture = np.zeros(rows.shape, dtype=bool)
    for group in _groups(frames).values():
        (
            direct[group],
            err[group],
            reference[group],
            scale[group],
            scale_err[group],
            count[group],
            spatial[group],
            use_aperture[group],
        ) = _calibrate(rows[group])
    mjd = np.array([f.mid_mjd_utc for f in frames])
    ids = np.array([f.exposure_id for f in frames])
    bands = np.array([f.filter for f in frames])
    exp = np.array([f.exposure_s for f in frames])
    detectors = np.array([_detector_number(f.detector) for f in frames])
    inputs = [f.provenance.get("input", {}) for f in frames]
    warnings = sorted(
        {str(warning) for p in inputs for warning in p.get("warnings", ())}
    )
    contexts = sorted({p["crds_context"] for p in inputs if p.get("crds_context")})
    if len(contexts) > 1:
        warnings.append(
            "Multiple CRDS calibration contexts. Check for relative zero-point shifts."
        )
    positions = [
        ((p.get("timing") or {}).get("ephemeris") or {}).get("midpoint_position_km")
        for p in inputs
    ]
    observer = None
    if all(x is not None for x in positions):
        xyz = np.asarray(positions, float)
        if xyz.shape == (len(frames), 3) and np.isfinite(xyz).all():
            observer = xyz.T
    curves = []
    for source in sources:
        k = index.get(source.source_id)
        if k is None or rows["identity"][0, k : k + 1].tobytes() != source_identity(
            source
        ):
            raise ValueError(
                "Source identity or coordinates do not match this frame cache."
            )
        star = rows[:, k]
        bjd_ok = np.all(np.isfinite(star["bjd_tdb"]))
        metadata = {
            "photometry": "native_forced_scene"
            if np.any(use_aperture[:, k])
            else "native_forced_psf",
            "scene_aperture_exposures": int(use_aperture[:, k].sum()),
            "flux_unit": frames[0].unit,
            "warnings": warnings,
            "crds_contexts": contexts,
            "reference": "per_detector_band_median",
            "ensemble": "leave_one_out_log_median",
            "spatial_correction_exposures": int(np.count_nonzero(spatial[:, k])),
            "uncorrected_exposures": int(np.count_nonzero(count[:, k] < 3)),
            "quality_bits": {q.name: int(q) for q in Quality},
            "timing": "observer_barycentric" if bjd_ok else "uniform_utc_fallback",
        }
        extras = {
            key: star[key].copy()
            for key in (
                "centroid_dx",
                "centroid_dy",
                "neighbors",
                "nearest_px",
                "blend_fraction",
                "background",
                "reduced_chi2",
                "effective_chi2",
                "confusion_noise",
                "confusion_ratio",
                "scene_flux",
                "scene_error",
                "masked_fraction",
                "aperture_flux",
                "aperture_error",
                "core_dq",
                "mask_dq",
                "information_fraction",
                "covariance_inflation",
                "robust_outliers",
            )
        }
        extras.update(
            raw_flux=np.where(use_aperture[:, k], star["scene_flux"], star["flux"]),
            raw_error=np.where(use_aperture[:, k], star["scene_error"], star["error"]),
            psf_flux=star["flux"].copy(),
            psf_error=star["error"].copy(),
            scene_aperture_used=use_aperture[:, k].copy(),
            difference_flux=direct[:, k] - reference[:, k],
            x_px=star["x"].copy(),
            y_px=star["y"].copy(),
            detector=detectors,
            ensemble_scale=scale[:, k].copy(),
            spatial_scale=np.exp(spatial[:, k]),
            ensemble_relative_error=scale_err[:, k].copy(),
            comparison_count=count[:, k].astype(int),
            mid_mjd_utc=mjd,
        )
        if observer is not None:
            extras.update(
                observer_x_km=observer[0],
                observer_y_km=observer[1],
                observer_z_km=observer[2],
            )
        curves.append(
            LightCurve(
                source=source,
                time=star["bjd_tdb"].copy() if bjd_ok else mjd,
                flux=direct[:, k].copy(),
                error=err[:, k].copy(),
                quality=star["quality"].copy(),
                band=bands,
                exposure_s=exp,
                exposure_id=ids,
                metadata=metadata,
                reference_flux=reference[:, k].copy(),
                time_system="BJD_TDB" if bjd_ok else "MJD_UTC",
                extras=extras,
            )
        )
    return curves
