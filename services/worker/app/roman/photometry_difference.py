"""Event localization from independent pairs of native detector cutouts."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from pathlib import Path

import numpy as np
from scipy import ndimage
from scipy.optimize import least_squares, linear_sum_assignment
from scipy.signal import convolve2d

from .models import json_safe
from .photometry_cache import FramePhotometry, RADIUS, atomic_save, read_stamp
from .photometry_ensemble import _calibrate, _groups, _index_frames

_Y, _X = np.mgrid[-RADIUS : RADIUS + 1, -RADIUS : RADIUS + 1]
_DISK = np.hypot(_X, _Y) <= RADIUS


def _phase(row):
    xy = np.stack([row["x"], row["y"]], axis=-1)
    return xy - np.floor(xy + 0.5)


def _pairs(times, rows, incoming, outgoing):
    """Avoid double counting the noise of a reference used multiple times."""
    pi, po = _phase(rows[incoming]), _phase(rows[outgoing])
    phase_cost = np.linalg.norm(pi[:, None, :] - po[None, :, :], axis=-1)
    days = abs(times[incoming, None] - times[None, outgoing])
    left, right = linear_sum_assignment(phase_cost + 0.20 * np.log1p(days * 24))
    return [(incoming[i], outgoing[j]) for i, j in zip(left, right)]


def _prepare(stamp, row, scale):
    dx, dy = _phase(row)
    sky = (
        row["background"]
        + (_X - dx) * row["gradient_x"]
        + (_Y - dy) * row["gradient_y"]
    )
    image = (stamp["data"].astype(float) - sky) / scale
    err = stamp["err"].astype(float) / scale
    kernel = np.maximum(stamp["psf"].astype(float), 0)
    kernel /= max(kernel.sum(), 1e-20)
    valid = np.isfinite(err) & (err > 0) & np.isfinite(image)
    return np.where(valid, image, 0), np.where(valid, err**2, 0), kernel, valid


def _conv(image, kernel):
    return convolve2d(image, kernel, mode="same")


def _pair_image(event, control, phase, sign, relative_error):
    """Cross-convolution cancels static stars even when the two PSFs differ."""
    ei, ev, ek, eg = event
    ci, cv, ck, cg = control
    image_e = _conv(ei, ck)
    image_c = _conv(ci, ek)
    difference = sign * (image_e - image_c)
    var = _conv(ev, ck**2) + _conv(cv, ek**2)
    var += (image_e * relative_error[0]) ** 2 + (image_c * relative_error[1]) ** 2
    # The two native PSFs include their fractional pixel centers. The
    # cross-convolved source sits at the sum of those phases.
    shift = -phase[::-1]
    good = (_conv(eg.astype(float), ck) > 0.98) & (_conv(cg.astype(float), ek) > 0.98)

    def center(a, order=3):
        return ndimage.shift(a, shift, order=order, mode="constant", cval=0.0)

    valid = center(good.astype(float), 1) > 0.95
    variance = center(var, 1)
    valid &= (variance > 0) & _DISK
    nea = 2.0 / max(np.sum(ek**2) + np.sum(ck**2), 1e-20)
    return (
        center(difference),
        center(image_c),
        variance,
        valid,
        center(_conv(ek, ck)),
        nea,
    )


def _stack(pairs):
    difference, reference, variance, valid, template, nea = map(np.asarray, zip(*pairs))
    w = np.where(valid, 1.0 / np.maximum(variance, 1e-30), 0.0)
    weight = w.sum(axis=0)
    supported = (weight > 0) & (valid.sum(axis=0) >= max(1, len(pairs) // 5))

    def combine(data):
        return (w * data).sum(axis=0) / np.maximum(weight, 1e-30)

    mean = combine(difference)
    scatter = (w * (difference - mean[None]) ** 2).sum(axis=0)
    scatter /= np.maximum(valid.sum(axis=0) - 1, 1)
    err = np.sqrt(np.maximum(scatter, 1.0) / np.maximum(weight, 1e-30))
    return (
        np.where(supported, mean, np.nan),
        np.where(supported, combine(reference), np.nan),
        np.where(supported, err, np.nan),
        np.mean(template, axis=0),
        float(np.mean(nea)),
    )


def _locate(difference, error, template, nea, registration_error):
    ok = np.isfinite(error) & np.isfinite(difference) & (error > 0)
    if ok.sum() < 28 or (ok & (np.hypot(_X, _Y) < 2.0)).sum() < 4:
        return {"reason": "Insufficient unmasked pixels for a difference fit."}
    sigma = error[ok]
    values = difference[ok] / sigma
    plane = np.column_stack([np.ones_like(sigma), _X[ok], _Y[ok]]) / sigma[:, None]
    inverse = np.linalg.pinv(plane)
    detrended = values - plane @ (inverse @ values)
    # Search the whole usable region, not just the target's own PSF core.
    coeff = ndimage.spline_filter(template, order=3)

    def response(dx, dy):
        return (
            ndimage.map_coordinates(
                coeff,
                [_Y[ok] + RADIUS - dy, _X[ok] + RADIUS - dx],
                prefilter=False,
                order=3,
                # Interpolate across the stamp boundary. An abrupt jump to
                # zero can trap the centroid at its integer seed when the
                # optimizer takes finite differences in position.
                mode="grid-constant",
            )
            / sigma
        )

    def projected(dx, dy):
        profile = response(dx, dy)
        return profile - plane @ (inverse @ profile)

    def score(dx, dy):
        shape = projected(dx, dy)
        norm = max(np.linalg.norm(shape), 1e-20)
        return (float(detrended @ shape / norm), dx, dy, norm)

    candidates = [
        score(x, y) for x, y in zip(_X.ravel(), _Y.ravel()) if x * x + y * y <= 20
    ]
    peak, dx, dy, norm = max(candidates)
    if peak <= 0:
        return {"reason": "No difference flux of the requested sign."}

    def residual(params):
        dx, dy, amplitude = params
        return detrended - amplitude * projected(dx, dy)

    fit = least_squares(
        residual,
        [dx, dy, peak / norm],
        bounds=([-5, -5, 0], [5, 5, np.inf]),
        max_nfev=60,
        x_scale="jac",
    )
    if not fit.success or np.linalg.matrix_rank(fit.jac) < 3:
        return {"reason": "The difference photocenter did not converge."}
    dx, dy, amp = fit.x
    # Error images carry single-pixel propagated errors. Cross-convolution
    # correlates adjacent pixels. Apply a conservative noise-equivalent area.
    chi2 = np.sum(fit.fun**2) / max(len(values) - 6, 1)
    covariance = np.linalg.pinv(fit.jac.T @ fit.jac) * max(1.0, chi2) * max(1.0, nea)
    error_px = np.sqrt(
        max(np.linalg.eigvalsh(covariance[:2, :2]).max(), 0.0) + registration_error**2
    )
    amp_err = np.sqrt(max(covariance[2, 2], 1e-30))
    snr = amp / amp_err
    offset = np.hypot(dx, dy)
    model = amp * projected(dx, dy)
    anti = -min(candidate[0] for candidate in candidates)
    ambiguous = anti > 0.78 * np.linalg.norm(model)
    if snr < 5.0 or error_px > 0.4:
        status, reason = "unresolved", "Difference signal is weak or poorly localized."
    elif offset > 4.5:
        status, reason = (
            "unresolved",
            "The peak is at the edge of the localization region.",
        )
    elif ambiguous:
        status, reason = (
            "unresolved",
            "Strong opposite-sign residual indicates a possible dipole.",
        )
    elif offset > max(0.55, 3.0 * error_px):
        status, reason = (
            "off_target",
            "Difference photocenter is significantly displaced.",
        )
    elif offset < max(0.30, 2.0 * error_px) and offset < 0.55:
        status, reason = (
            "consistent",
            "Difference photocenter is consistent with the forced position.",
        )
    else:
        status, reason = "unresolved", "Displacement is ambiguous at this resolution."
    return {
        "status": status,
        "reason": reason,
        "offset_px": offset,
        "offset_error_px": error_px,
        "dx_px": dx,
        "dy_px": dy,
        "snr": snr,
        "difference_amplitude": amp,
        "difference_amplitude_error": amp_err,
        "reduced_chi2": chi2,
        "correlation_area_px": nea,
        "fitted_pixels": int(ok.sum()),
    }


def _pair_strength(pair, dx, dy):
    """Signed matched-filter support at the fitted position in one pair."""
    image, _, variance, valid, psf, area = pair
    if valid.sum() < 12:
        return np.nan
    sigma = np.sqrt(variance[valid])
    model = ndimage.shift(psf, [dy, dx], order=3)[valid] / sigma
    plane = (
        np.column_stack([np.ones_like(sigma), _X[valid], _Y[valid]]) / sigma[:, None]
    )
    model -= plane @ np.linalg.lstsq(plane, model, rcond=None)[0]
    norm = np.linalg.norm(model) * np.sqrt(max(1.0, area))
    return (image[valid] / sigma) @ model / norm if norm > 0 else np.nan


def _orientations(members, maps):
    """Keep sky-to-detector geometry fixed across roll changes and seasons."""
    clusters = []
    for j in members:
        jac = None if maps[j] is None else maps[j][2:]
        for reference, group in clusters:
            if (jac is None and reference is None) or (
                jac is not None
                and reference is not None
                and np.linalg.norm(jac - reference) <= 0.015 * np.linalg.norm(reference)
            ):
                group.append(j)
                break
        else:
            clusters.append((jac, [j]))
    return [group for _, group in clusters]


def _event_sky(mapping, dx, dy, error):
    """First-order tangent-plane localization, relative to the requested star."""
    from astropy.coordinates import SkyCoord
    from astropy import units as u

    ra, dec = mapping[:2]
    jacobian = mapping[2:].reshape(2, 2)
    east, north = jacobian @ np.array([dx, dy])
    point = SkyCoord(ra * u.deg, dec * u.deg).spherical_offsets_by(
        east * u.arcsec, north * u.arcsec
    )
    return {
        "ra_deg": point.ra.deg,
        "dec_deg": point.dec.deg,
        "east_arcsec": east,
        "north_arcsec": north,
        "offset_arcsec": np.hypot(east, north),
        "relative_error_arcsec": error * np.linalg.norm(jacobian, ord=2),
    }


def localize(
    measurements: Sequence[FramePhotometry | Path],
    source_id: str,
    in_event: Collection[str],
    out_event: Collection[str] | None = None,
    *,
    brightening: bool = False,
    save_to: Path | None = None,
) -> dict:
    """Localize a variable source on the detector, retaining unresolved outcomes."""
    result = {
        "status": "unresolved",
        "reason": "No usable in/out pair in one detector, band and orientation.",
        "offset_px": None,
        "offset_error_px": None,
        "dx_px": None,
        "dy_px": None,
        "snr": None,
        "in_count": 0,
        "out_count": 0,
        "pair_count": 0,
        "brightening": bool(brightening),
        "method": "paired_psf_cross_convolution",
        "warnings": [],
    }
    if not measurements:
        return result
    frames, rows = _index_frames(measurements)
    match = np.flatnonzero(frames[0].source_ids == source_id)
    if not len(match):
        raise ValueError("Unknown source ID for image localization.")
    k = match[0]
    incoming = set(in_event)
    outgoing = (
        {f.exposure_id for f in frames} - incoming
        if out_event is None
        else set(out_event)
    )
    if incoming & outgoing:
        raise ValueError("In-event and reference exposure IDs must be disjoint.")
    valid = rows[:, k]["quality"] == 0
    indices = [int(np.flatnonzero(f.source_ids == source_id)[0]) for f in frames]
    maps = [
        f.sky[idx] if f.sky is not None and np.isfinite(f.sky[idx]).all() else None
        for f, idx in zip(frames, indices)
    ]
    groups = []
    for (detector, band), members in _groups(frames).items():
        for roll in _orientations(members, maps):
            i = [j for j in roll if valid[j] and frames[j].exposure_id in incoming]
            o = [j for j in roll if valid[j] and frames[j].exposure_id in outgoing]
            if i and o:
                groups.append((min(len(i), len(o)), detector, band, members, i, o))
    if not groups:
        return result
    _, detector, band, members, i, o = max(groups, key=lambda g: g[0])
    result.update(detector=detector, filter=band, in_count=len(i), out_count=len(o))
    _, _, _, scale, err, comparison_count, _, _ = _calibrate(rows[members])
    lookup = {idx: j for j, idx in enumerate(members)}
    times = np.array([f.mid_mjd_utc for f in frames])
    pairs = []

    def prepared(j):
        stamp = read_stamp(measurements[j], indices[j])
        return (
            None if stamp is None else _prepare(stamp, rows[j, k], scale[lookup[j], k])
        )

    used = []
    paired_indices = []
    for a, b in _pairs(times, rows[:, k], i, o):
        event, control = prepared(a), prepared(b)
        if event is None or control is None:
            continue
        pair = _pair_image(
            event,
            control,
            _phase(rows[a, k]) + _phase(rows[b, k]),
            1.0 if brightening else -1.0,
            (err[lookup[a], k], err[lookup[b], k]),
        )
        if np.count_nonzero(pair[3]) < 4:
            continue
        pairs.append(pair)
        used.append([frames[a].exposure_id, frames[b].exposure_id])
        paired_indices.extend([a, b])
    result.update(pair_count=len(pairs), pairs=used)
    if not pairs:
        result["reason"] = "No usable cached pixel pairs for this source."
        return result
    diff, ref, error, template, nea = _stack(pairs)
    if save_to is not None:
        atomic_save(
            save_to, difference=diff, reference=ref, error=error, template=template
        )
    if len(pairs) == 1:
        result["warnings"].append(
            "Only one independent pair. Inspect both exposures for outliers."
        )
    if any(comparison_count[lookup[j], k] < 3 for j in paired_indices):
        result["warnings"].append(
            "Some exposures lack a comparison-star throughput correction."
        )
    flagged = np.count_nonzero(rows["core_dq"][paired_indices, k])
    result["flagged_cores"] = int(flagged)
    if flagged:
        result["warnings"].append(
            "Flagged core pixels retained. Repeat with strict DQ masking."
        )
    scatter = [
        frames[j].provenance.get("astrometry", {}).get("median_residual_px")
        for j in paired_indices
    ]
    measured = [value for value in scatter if value is not None and np.isfinite(value)]
    floor = max(0.03, float(np.median(measured))) if measured else 0.03
    result["registration_floor_px"] = floor
    result.update(_locate(diff, error, template, nea, floor))
    if result["status"] == "unresolved":
        # An unmodeled brightening can leak into a nearby target as an
        # apparent dip (or vice versa). Preserve its location and true sign.
        reverse = _locate(-diff, error, template, nea, floor)
        if reverse.get("status") == "off_target" and reverse["snr"] > 1.25 * (
            result["snr"] or 0.0
        ):
            result["opposite_sign"] = {**reverse, "brightening": not brightening}
            result["warnings"].append(
                "A stronger off-target source varies with the opposite sign."
            )
    if result["dx_px"] is not None:
        strengths = np.array(
            [_pair_strength(pair, result["dx_px"], result["dy_px"]) for pair in pairs]
        )
        result["pair_snr"] = strengths
        positive = np.maximum(strengths[np.isfinite(strengths)], 0.0)
        if len(positive) >= 3 and positive.max() > 0.9 * positive.sum():
            result["warnings"].append(
                "One pair supplies most of the signal. Verify independent epochs."
            )

    # Compare against the carried roster only. Absence of a resolved nearby
    # roster object is not evidence against an unresolved blend.
    if result["status"] != "unresolved":
        dx, dy = result["dx_px"], result["dy_px"]
        anchor = next(j for j in i if frames[j].exposure_id == used[0][0])
        if maps[anchor] is not None:
            result["sky"] = _event_sky(maps[anchor], dx, dy, result["offset_error_px"])
            result["sky"]["mjd_utc"] = frames[anchor].mid_mjd_utc
        sample = rows[anchor]
        distances = np.hypot(
            sample["x"] - sample["x"][k] - dx, sample["y"] - sample["y"][k] - dy
        )
        distances[k] = np.inf
        distances[~np.isfinite(distances)] = np.inf
        closest = np.argmin(distances)
        if distances[closest] < 2.0:
            result.update(
                nearest_neighbor_id=str(frames[0].source_ids[closest]),
                neighbor_to_peak_px=distances[closest],
            )
    return json_safe(result)
