"""Forced, neighbor-aware Roman time-series photometry on native WFI pixels."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

from .models import Source
from .photometry_difference import localize
from .photometry_ensemble import build_curves
from .photometry_cache import (
    RADIUS,
    SIDE,
    ROW_DTYPE,
    STAMP_DTYPE,
    FramePhotometry,
    Quality,
    load_frame_photometry,
    source_identity,
)
from .photometry_psf import (
    EffectivePSF,
    GaussianPSF,
    calibrate_psf,
    find_peaks,
    inject_frame,
    pixels,
    refine_centers,
    refine_pairs,
    supplied_psf,
)

__all__ = [
    "localize",
    "build_curves",
    "EffectivePSF",
    "FramePhotometry",
    "GaussianPSF",
    "Quality",
    "detect_sources",
    "select_comparisons",
    "inject_frame",
    "extract_frame",
    "load_frame_photometry",
]

_MAX_NEIGHBORS = 12


def _check_image(frame):
    shape = frame.data.shape
    if (
        len(shape) != 2
        or min(shape) < SIDE
        or frame.usable.dtype != np.bool_
        or any(arr.shape != shape for arr in (frame.err, frame.dq, frame.usable))
    ):
        raise ValueError(
            "Expected matching 2-D detector data, error, DQ and good-pixel mask."
        )


def _inside(xy, shape):
    return np.all(
        (xy >= RADIUS - 0.5) & (xy < np.array(shape[::-1]) - RADIUS - 0.5), axis=1
    )


def _deblend(frame, psf, xy, companions):
    dist = np.linalg.norm(xy - companions, axis=1)
    nearby = (
        (dist > 1.3) & (dist < 4.0) & _inside((xy + companions) / 2, frame.data.shape)
    )
    if nearby.any():
        xy[nearby] = refine_pairs(frame, xy[nearby], companions[nearby], psf)
    return nearby


def detect_sources(frame, limit: int = 1000) -> list[Source]:
    """Create a deterministic, S/N-ranked ICRS roster on a reference frame."""
    _check_image(frame)
    if not isinstance(limit, int) or limit < 1:
        raise ValueError("A positive source limit is required.")
    peaks = find_peaks(frame)
    if not len(peaks.xy):
        return []
    psf = calibrate_psf(frame, peaks)
    idx = np.flatnonzero(_inside(peaks.xy, frame.data.shape))
    idx = idx[np.argsort(-peaks.snr[idx], kind="stable")[: max(3 * limit, 200)]]
    selected = []
    neighbor = cKDTree(peaks.xy).query(peaks.xy[idx], k=2)[1][:, 1]
    # Penalize extended and spike-like peaks using the stellar profile in
    # addition to S/N. Do not prune close pairs from the scene.
    for i in range(0, len(idx), 256):
        sub = idx[i : i + 256]
        xy = refine_centers(frame, peaks.xy[sub], psf)
        companions = peaks.xy[np.minimum(neighbor[i : i + 256], len(peaks.xy) - 1)]
        nearby = _deblend(frame, psf, xy, companions)
        dx, dy, data, err, _ = pixels(frame, xy, 2)
        model = psf.evaluate(dx, dy, *xy.T)
        data -= np.median(data, axis=1, keepdims=True)
        ok = np.isfinite(err)
        data[~ok], model[~ok] = 0, 0
        # A bright neighbor can dominate the outermost pixels. For a
        # resolved pair measure morphology on the deblended peak's core.
        taper = np.minimum(1.0, (1.3 / np.maximum(np.hypot(dx, dy), 1e-20)) ** 3)
        data[nearby] *= taper[nearby]
        model[nearby] *= taper[nearby]
        norm = np.linalg.norm(model, axis=1) * np.linalg.norm(data, axis=1)
        similarity = (model * data).sum(axis=1) / np.maximum(norm, 1e-20)
        score = peaks.snr[sub] * similarity**4
        for k in np.flatnonzero((similarity > 0.75) & _inside(xy, frame.data.shape)):
            selected.append((float(score[k]), *xy[k], float(peaks.snr[sub[k]])))
    selected.sort(key=lambda row: -row[0])
    if not selected:
        return []
    _, x, y, snr = np.array(selected[:limit]).T
    ra, dec = frame.pixel_to_world(x, y)
    return [
        Source(
            f"{frame.detector}-{a:011.7f}{d:+011.7f}",
            float(a),
            float(d),
            {
                "reference_x_px": float(xx),
                "reference_y_px": float(yy),
                "detection_snr": float(ss),
                "detector": frame.detector,
                "ref_epoch": 2000.0 + (frame.mid_mjd_utc - 51544.5) / 365.25,
            },
        )
        for a, d, xx, yy, ss in zip(np.atleast_1d(ra), np.atleast_1d(dec), x, y, snr)
        if np.isfinite([a, d]).all()
    ]


def select_comparisons(
    frame, sources: Sequence[Source], limit: int = 32
) -> list[Source]:
    """Select extra, isolated reference candidates once on the first exposure.

    Persist this list with the science roster. Variability and per-frame DQ
    checks are applied later, using all epochs, before any star sets a scale.
    """
    if not isinstance(limit, int) or limit < 1:
        raise ValueError("A positive comparison limit is required.")
    detected = detect_sources(frame, limit=max(8 * limit, 128))
    if not detected:
        return []
    xy = np.array(
        [[s.metadata["reference_x_px"], s.metadata["reference_y_px"]] for s in detected]
    )
    isolated = cKDTree(xy).query(xy, k=2)[0][:, 1] > RADIUS
    known = {s.source_id for s in sources}
    if sources:
        positions, _, _ = _project(frame, sources)
        positions = positions[np.isfinite(positions).all(axis=1)]
        if len(positions):
            isolated &= cKDTree(positions).query(xy)[0] > RADIUS
    # Even in a partial-ramp sensitivity run prefer unflagged comparison
    # cores to stars with some reads lost to saturation or a jump.
    x, y = np.floor(xy + 0.5).astype(int).T
    priority = np.argsort(frame.dq[y, x] != 0, kind="stable")
    accepted = []
    for i in priority:
        star = detected[i]
        if not isolated[i] or star.source_id in known:
            continue
        accepted.append(
            Source(
                star.source_id,
                star.ra_deg,
                star.dec_deg,
                {**star.metadata, "comparison_candidate": True},
            )
        )
        if len(accepted) >= limit:
            break
    return accepted


def _sky_position(source, year):
    """Linear proper motion in the tangent basis, with Gaia's mu_alpha*."""
    meta = source.metadata
    required = ("ref_epoch", "pmra_masyr", "pmdec_masyr")
    if all(meta.get(k) is None for k in required[1:]):
        return source.ra_deg, source.dec_deg
    if any(meta.get(k) is None for k in required):
        raise ValueError("A proper motion requires both components and ref_epoch.")
    epoch, pmra, pmdec = [float(meta[k]) for k in required]
    if not np.isfinite([epoch, pmra, pmdec]).all():
        raise ValueError("Invalid proper motion or reference year.")
    a, d = np.deg2rad([source.ra_deg, source.dec_deg])
    c, s = np.cos(a), np.sin(a)
    unit = np.array([c * np.cos(d), s * np.cos(d), np.sin(d)])
    east, north = (
        np.array([-s, c, 0.0]),
        np.array([-c * np.sin(d), -s * np.sin(d), np.cos(d)]),
    )
    x, y, z = unit + np.deg2rad((year - epoch) / 3600000.0) * (
        pmra * east + pmdec * north
    )
    return np.rad2deg(np.arctan2(y, x)) % 360, np.rad2deg(np.arctan2(z, np.hypot(x, y)))


def _project(frame, sources):
    sky = np.array([s.ra_deg is not None for s in sources])
    coords = np.full((len(sources), 2), np.nan)
    bjd = np.full(len(sources), np.nan)
    if sky.any():
        year = 2000.0 + (frame.mid_mjd_utc - 51544.5) / 365.25
        ra, dec = np.asarray(
            [_sky_position(s, year) for s in sources if s.ra_deg is not None]
        ).T
        coords[sky] = np.column_stack(frame.world_to_pixel(ra, dec))
        if getattr(frame, "has_barycentric_time", hasattr(frame, "bjd_tdb")):
            bjd[sky] = frame.bjd_tdb(ra, dec)
    for k in np.flatnonzero(~sky):
        meta = sources[k].metadata
        if not all(meta.get(key) is not None for key in ("x_px", "y_px")):
            raise ValueError(
                "A forced source needs sky coordinates or fixed x_px and y_px."
            )
        coords[k] = float(meta["x_px"]), float(meta["y_px"])
    return coords, bjd, sky


def _local_sky(frame, xy, sky):
    """Tangent-plane Jacobian at each requested ICRS position, in arcsec/pixel."""
    inside = sky & _inside(xy, frame.data.shape)
    if not inside.any() or not hasattr(frame, "pixel_to_world"):
        return None
    x, y = xy[inside].T
    ra, dec = frame.pixel_to_world(np.r_[x, x + 1, x], np.r_[y, y, y + 1])
    a, d = np.asarray(ra).reshape(3, -1), np.asarray(dec).reshape(3, -1)
    east = ((a[1:] - a[0] + 180) % 360 - 180) * np.cos(np.deg2rad(d[0])) * 3600
    north = (d[1:] - d[0]) * 3600
    grid = np.full((len(xy), 6), np.nan)
    grid[inside] = np.vstack([a[0], d[0], east, north]).T
    return grid


def _register(frame, psf, peaks, xy, sky):
    """Robust translation or affine residual on top of the calibrated GWCS."""
    usable = np.flatnonzero(sky & np.isfinite(xy).all(axis=1))
    fallback = {"mode": "wcs" if sky.any() else "fixed_pixels", "anchors": 0}
    if len(usable) < 4 or len(peaks.xy) < 4:
        return fallback
    anchors = xy[usable]
    tree = cKDTree(peaks.xy)
    dist, nearest = tree.query(anchors)
    # Reciprocal nearest-neighbor criterion prevents duplicate anchors.
    rev = cKDTree(anchors).query(peaks.xy[nearest])[1]
    matched = np.flatnonzero((dist < 1.8) & (rev == np.arange(len(dist))))
    if len(matched) < 4:
        return fallback
    matched = matched[np.argsort(-peaks.snr[nearest[matched]])[:512]]
    fit_xy = anchors[matched]
    measured = refine_centers(frame, peaks.xy[nearest[matched]], psf)
    delta = measured - fit_xy
    dims = np.array(frame.data.shape[::-1])

    def basis(pts):
        return np.column_stack((np.ones(len(pts)), pts / dims - 0.5))

    design = basis(fit_xy)
    solution = np.zeros((3, 2))
    solution[0] = np.median(delta, axis=0)
    affine = False
    for _ in range(4):
        residual = np.linalg.norm(delta - design @ solution, axis=1)
        limit = np.clip(3 * np.median(residual), 0.04, 0.55)
        ok = residual < limit
        if ok.sum() < max(4, len(matched) // 3):
            return fallback
        affine = ok.sum() >= 20 and np.linalg.cond(design[ok]) < 12
        if affine:
            solution = np.linalg.lstsq(design[ok], delta[ok], rcond=None)[0]
        else:
            solution[:] = 0
            solution[0] = np.median(delta[ok], axis=0)
    scatter = np.median(np.linalg.norm(delta[ok] - design[ok] @ solution, axis=1))
    if scatter > 0.25:
        return fallback
    xy[usable] += basis(anchors) @ solution
    return {
        "mode": "affine" if affine else "translation",
        "anchors": int(ok.sum()),
        "median_residual_px": float(scatter),
        "coefficients_px": solution.tolist(),
    }


def _neighbors(frame, psf, xy, valid, peaks):
    """Include carried roster positions and current detections missing from it."""
    known = np.flatnonzero(np.isfinite(xy).all(axis=1))
    roster = xy[known]
    distance, _ = cKDTree(roster).query(peaks.xy)
    unknown = peaks.xy[distance > 1.05]
    # PSF centroiding only where the extra source can affect a target stamp.
    dist, nearest = cKDTree(xy[valid]).query(unknown)
    close = dist < RADIUS + 0.5
    unseen = unknown[close]
    nearby = xy[valid[nearest[close]]]
    for start in range(0, len(unseen), 256):
        refined = refine_centers(frame, unseen[start : start + 256], psf)
        _deblend(frame, psf, refined, nearby[start : start + 256])
        unseen[start : start + 256] = refined
    points = np.concatenate((roster, unseen))
    tree = cKDTree(points)
    distances, ids = tree.query(
        xy[valid], k=_MAX_NEIGHBORS + 2, distance_upper_bound=RADIUS
    )
    # Remove self by identity, not distance. Coincident sources are confused.
    self_idx = np.searchsorted(known, valid)
    distances[ids == self_idx[:, None]] = np.inf
    order = np.argsort(distances, axis=1, kind="stable")
    distances = np.take_along_axis(distances, order, axis=1)
    ids = np.take_along_axis(ids, order, axis=1)
    return points, distances, ids


def _aperture(dx, dy, data, err):
    """Independent circular aperture with an annular sky, no neighbor subtraction."""
    from photutils.geometry import circular_overlap_grid

    area = np.array(
        [
            circular_overlap_grid(
                x - 0.5, x + SIDE - 0.5, y - 0.5, y + SIDE - 0.5, SIDE, SIDE, 2.5, 1, 0
            )
            for x, y in zip(dx[:, 0], dy[:, 0])
        ]
    ).reshape(data.shape)
    r = np.hypot(dx, dy)
    good = np.isfinite(err)
    sky_mask = good & (r >= 4) & (r <= RADIUS)
    sky = np.ma.masked_where(~sky_mask, data)
    median = np.ma.median(sky, axis=1).filled(np.nan)
    mad = np.ma.median(abs(sky - median[:, None]), axis=1).filled(np.nan) * 1.4826
    flux = ((data - median[:, None]) * area).sum(axis=1)
    variance = ((area * np.where(good, err, 0.0)) ** 2).sum(axis=1)
    variance += (
        np.pi / 2 * (area.sum(axis=1) * mad) ** 2 / np.maximum(sky_mask.sum(axis=1), 1)
    )
    # Any missing core makes this diagnostic unavailable, never fill it from the PSF.
    unavailable = (~good & (area > 1e-5)).any(axis=1) | (sky_mask.sum(axis=1) < 12)
    flux[unavailable], variance[unavailable] = np.nan, np.nan
    return flux, np.sqrt(variance), area


def _fit(design, data, err, area, rows):
    """Iteratively downweight isolated discrepancies, retaining a signed amplitude."""
    ok = np.isfinite(err)
    w = 1.0 / err**2
    typical_noise = np.ma.median(np.ma.masked_where(~ok, err), axis=1).filled(1.0)
    excess = np.zeros(len(data))
    dof = np.maximum(ok.sum(axis=1) - design.shape[2], 1)
    failed = np.zeros(len(design), dtype=bool)
    for step in range(3):
        transpose = np.swapaxes(w[..., None] * design, 1, 2)
        normal = transpose @ design
        # Normalize columns before testing rank. Flux, gradients and constant
        # sky differ by orders of magnitude even for isolated perfect PSFs.
        norm = np.sqrt(np.maximum(normal.diagonal(axis1=1, axis2=2), 1e-30))
        scale = norm[:, :, None] * norm[:, None, :]
        correlation = normal / scale
        eigenvalues, axes = np.linalg.eigh(correlation)
        failed |= eigenvalues[:, 0] < 1e-7
        eigenvalues[failed] = 1.0
        covariance = (
            (axes / eigenvalues[:, None, :]) @ np.swapaxes(axes, 1, 2)
        ) / scale
        coef = (covariance @ (transpose @ data[..., None]))[..., 0]
        residual = data - (design @ coef[..., None])[..., 0]
        z = residual / err
        scatter = np.ma.median(np.ma.masked_where(~ok, abs(z)), axis=1).filled(1.0)
        scatter = np.maximum(1.0, 1.4826 * scatter * np.sqrt(ok.sum(axis=1) / dof))
        if step < 2:
            # In a bulge image the structure left by unresolved stars is
            # additive sky confusion. Multiplying the photon errors by a
            # single chi-square factor would perversely suppress the core.
            excess = np.where(
                scatter > 1.5, typical_noise * np.sqrt(scatter**2 - 1.0), 0.0
            )
            noise = np.hypot(err, excess[:, None])
            robust = np.maximum(abs(residual) / (3.5 * noise), 1.0)
            w = (1.0 / (robust * noise)) ** 2
    outliers = abs(residual) > 4.5 * np.hypot(err, excess[:, None])
    chi2 = (z**2).sum(axis=1) / dof
    # Report the untrimmed chi², but keep a single bad wing pixel from
    # arbitrarily scaling uncertainty on the fitted core.
    reduced = (w * residual**2).sum(axis=1) / dof
    error = np.sqrt(np.maximum(1.0, reduced) * np.maximum(covariance[:, 0, 0], 0))
    inflation = covariance[:, 0, 0] * normal[:, 0, 0]
    rows["confusion_noise"] = excess
    rows["confusion_ratio"] = excess / typical_noise
    rows["effective_chi2"] = reduced
    rows["flux"] = coef[:, 0]
    rows["error"] = error
    rows["background"], rows["gradient_x"], rows["gradient_y"] = coef[:, 1:4].T
    rows["reduced_chi2"] = chi2
    rows["covariance_inflation"] = inflation
    rows["robust_outliers"] = outliers.sum(axis=1)

    # Add the encircled-energy corrected PSF residual to the forced
    # amplitude. Algebraically this sums the target aperture after subtracting
    # fitted neighbors and sky. Propagate the *same-pixel* covariance through
    # the complete linear estimator with the final robust weights held fixed.
    response = design[:, :, 0]
    encircled = (area * ok * response).sum(axis=1)
    covered = encircled > 0.75 * (area * response).sum(axis=1)
    aperture = area * ok / np.maximum(encircled[:, None], 1e-20)
    correction = aperture[:, None, :] @ design
    correction[:, :, 0] -= 1
    operator = aperture - (correction @ covariance @ transpose)[:, 0, :]
    variance = (operator**2 * np.where(ok, err**2 + excess[:, None] ** 2, 0)).sum(
        axis=1
    )
    reliable = covered & ~failed & (encircled > 0) & (variance > 0)
    scene = coef[:, 0] + np.sum(aperture * residual, axis=1)
    rows["scene_flux"] = np.where(reliable, scene, np.nan)
    rows["scene_error"] = np.where(
        reliable, np.sqrt(variance * np.maximum(reduced, 1.0)), np.nan
    )
    return coef, error, residual, failed


def _measure(frame, psf, xy, neighbors, rows, stamps):
    dx, dy, data, err, dq = pixels(frame, xy, RADIUS, dq=True)
    x, y = xy.T
    target = psf.evaluate(dx, dy, x, y)
    columns = [target, np.ones_like(data), dx, dy]
    for nx, ny in np.moveaxis(neighbors, 1, 0).transpose(0, 2, 1):
        columns.append(
            psf.evaluate(dx + (x - nx)[:, None], dy + (y - ny)[:, None], nx, ny)
        )
    design = np.stack(columns, axis=2)
    rows["aperture_flux"], rows["aperture_error"], area = _aperture(dx, dy, data, err)
    coef, error, residual, failed = _fit(design, data, err, area, rows)
    good = np.isfinite(err)
    rows["masked_fraction"] = 1 - good.mean(axis=1)
    sensitivity = (target**2 * good).sum(axis=1) / np.maximum(
        (target**2).sum(axis=1), 1e-30
    )
    rows["information_fraction"] = sensitivity
    rows["mask_dq"] = np.bitwise_or.reduce(dq, axis=1)
    rows["core_dq"] = dq[:, SIDE * SIDE // 2]
    weighted = np.maximum(0.0, target) / err**2
    norm = np.maximum((weighted * target).sum(axis=1), 1e-30)
    other = (design[:, :, 4:] @ np.maximum(coef[:, 4:, None], 0.0))[..., 0]
    leak = np.maximum((weighted * other).sum(axis=1) / norm, 0.0)
    rows["blend_fraction"] = leak / np.maximum(leak + abs(coef[:, 0]), 1e-30)
    # Local first-order PSF photocenter, conditional on the forced fit.
    deriv = np.stack(
        [
            (psf.evaluate(dx - a, dy - b, x, y) - target) / 0.01
            for a, b in ((0.01, 0.0), (0.0, 0.01))
        ],
        axis=2,
    )
    t = np.swapaxes(deriv / err[..., None] ** 2, 1, 2)
    displacement = np.linalg.pinv(t @ deriv, hermitian=True) @ (t @ residual[..., None])
    safe = np.where(abs(coef[:, 0]) > 3 * error, coef[:, 0], np.nan)
    rows["centroid_dx"], rows["centroid_dy"] = (displacement[..., 0] / safe[:, None]).T
    q = rows["quality"]
    q[~good[:, SIDE * SIDE // 2] | (sensitivity < 0.6)] |= Quality.MASKED_CORE
    q[good.sum(axis=1) < max(45, design.shape[2] * 3)] |= Quality.FEW_PIXELS
    q[(rows["covariance_inflation"] > 12) | (rows["nearest_px"] < 0.4)] |= (
        Quality.CONFUSED
    )
    failed |= ~np.isfinite(error) | (error <= 0) | ~np.isfinite(coef[:, 0])
    q[failed] |= Quality.FAILED_FIT
    rows["flux"][failed] = rows["error"][failed] = np.nan
    if stamps is not None:
        for key, values in (("data", data), ("err", err), ("dq", dq), ("psf", target)):
            stamps[key] = values.reshape(stamps.shape)


def extract_frame(
    frame,
    sources: Sequence[Source],
    *,
    exposure_id: str,
    save_to: Path | None = None,
    keep_stamps: bool = True,
    psf=None,
) -> FramePhotometry:
    """Process one native detector image. Keep missing rows and explicit flags."""
    _check_image(frame)
    if not sources or len({s.source_id for s in sources}) != len(sources):
        raise ValueError("Provide at least one source and unique IDs.")
    xy, bjd, sky = _project(frame, sources)
    local_sky = _local_sky(frame, xy, sky)
    peaks = find_peaks(frame)
    model = calibrate_psf(frame, peaks) if psf is None else supplied_psf(psf, frame)
    registration = _register(frame, model, peaks, xy, sky)
    rows = np.zeros(len(sources), dtype=ROW_DTYPE)
    for k in rows.dtype.names:
        if rows[k].dtype.kind == "f":
            rows[k].fill(np.nan)
    rows["identity"] = [source_identity(s) for s in sources]
    rows["x"], rows["y"] = xy.T
    rows["bjd_tdb"] = bjd
    stamps = (
        np.zeros((len(rows), SIDE, SIDE), dtype=STAMP_DTYPE) if keep_stamps else None
    )
    inside = _inside(xy, frame.data.shape)
    rows["quality"][~inside] |= Quality.OUTSIDE
    valid = np.flatnonzero(inside)
    if len(valid):
        points, distances, idx = _neighbors(frame, model, xy, valid, peaks)
        counts = np.isfinite(distances).sum(axis=1)
        rows["neighbors"][valid] = counts
        rows["nearest_px"][valid] = distances[:, 0]
        rows["quality"][valid[counts > _MAX_NEIGHBORS]] |= Quality.OVERCROWDED
        for count in np.unique(counts[counts <= _MAX_NEIGHBORS]):
            group = np.flatnonzero(counts == count)
            for start in range(0, len(group), 256):
                ids = group[start : start + 256]
                target = valid[ids]
                block = rows[target]
                cutouts = stamps[target] if keep_stamps else None
                _measure(
                    frame, model, xy[target], points[idx[ids, :count]], block, cutouts
                )
                rows[target] = block
                if keep_stamps:
                    stamps[target] = cutouts
    measured = FramePhotometry(
        exposure_id=exposure_id,
        filter=frame.filter,
        detector=frame.detector,
        unit=str(getattr(frame, "unit", "image unit")),
        exposure_s=float(frame.exposure_s),
        mid_mjd_utc=float(frame.mid_mjd_utc),
        source_ids=np.array([s.source_id for s in sources]),
        rows=rows,
        stamps=stamps,
        sky=local_sky,
        provenance={
            "input": getattr(frame, "provenance", {}),
            "astrometry": registration,
            "psf": model.provenance,
            "detections": len(peaks.xy),
            "stamp_side_px": SIDE,
            "sky": "local_plane",
            "aperture_radius_px": 2.5,
            "neighbor_radius_px": RADIUS,
            "max_neighbors": _MAX_NEIGHBORS,
            "fixed_pixel_targets": int((~sky).sum()),
        },
    )
    if save_to is not None:
        measured.save(save_to)
    return measured
