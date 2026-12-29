"""Contiguous multiscale event and signed residual scans, plus control models."""

from __future__ import annotations

import math

import numpy as np
from scipy.ndimage import maximum_filter1d

from .lens_fit import fit_point, fit_finite, robust_sigma


def _prefix(x):
    return np.r_[0, np.cumsum(x)]


def _window_sums(prefix, size):
    return prefix[size:] - prefix[:-size]


def _sizes(minimum, maximum):
    k = minimum
    while k <= maximum:
        yield k
        k = max(k + 1, round(k * 1.45))


def _maxima(x, k):
    return maximum_filter1d(x, size=k, origin=(k - 1) // 2)[k - 1 :]


def _noise_scale(sums, size, contiguous):
    """Robust scatter of nonoverlapping block sums in noise units."""
    blocks = sums[::size][contiguous[::size]] / math.sqrt(size)
    if len(blocks) < 12:
        return 1.0
    # Avoid a fortuitous choice of block boundaries understating red noise.
    overlapping = sums[contiguous] / math.sqrt(size)
    return max(1.0, robust_sigma(blocks), robust_sigma(overlapping))


def _windows(t, z, threshold, minimum, *, max_days=None, residual=False):
    """Return the strongest supported intervals at every tested cadence scale."""
    if len(z) < minimum or np.count_nonzero(z > 1) < minimum:
        return []
    dt = np.diff(t)
    cadence = np.median(dt)
    limit = max(10 * cadence, 1e-9)
    # Winsorizing the search statistic prevents a single cosmic ray dominating
    # the location/width seed. Physical fits still see all measured fluxes.
    cap = max(threshold, np.partition(z, -minimum)[-minimum] * 2)
    clipped = np.clip(z, -cap, cap)
    prefix = _prefix(clipped)
    support = _prefix(z > 1)
    gaps = _prefix(np.r_[False, dt > limit])
    results = []
    maximum = max(minimum, len(t) // (3 if residual else 2))
    for k in _sizes(minimum, maximum):
        total = _window_sums(prefix, k)
        duration = t[k - 1 :] - t[: len(total)] + cadence
        continuous = gaps[k:] - gaps[1 : len(total) + 1] == 0
        # Estimate noise on *all* contiguous k-sample blocks. Applying the
        # physical-duration cut first can erase noisy controls near that cut.
        scale = _noise_scale(total, k, continuous) if residual else 1.0
        if max_days is not None:
            continuous &= duration <= max_days
        score = total / (math.sqrt(k) * scale)
        valid = (
            (score >= threshold) & continuous & (_window_sums(support, k) >= minimum)
        )
        if not np.any(valid):
            continue
        # Require positive evidence after removing the most significant epoch.
        rest = (total - _maxima(clipped, k)) / (math.sqrt(k - 1) * scale)
        valid &= rest >= 0.55 * threshold
        if not np.any(valid):
            continue
        # Keep separated peaks at one scale, including a second residual feature.
        for _ in range(3 if residual else 1):
            i = int(np.argmax(np.where(valid, score, -np.inf)))
            if not valid[i]:
                break
            part = slice(i, i + k)
            weights = np.maximum(0, clipped[part])
            center = np.average(t[part], weights=weights)
            results.append(
                {
                    "start": t[i],
                    "end": t[i + k - 1],
                    "epoch": center,
                    "peak_epoch": t[i + np.argmax(z[part])],
                    "duration_hours": 24 * duration[i],
                    "n_points": k,
                    "snr": score[i],
                    "leave_one_out_snr": rest[i],
                    "noise_scale": scale,
                }
            )
            valid[max(0, i - k + 1) : i + k] = False
    return results


def _visit_bounds(t):
    dt = np.diff(t)
    breaks = np.flatnonzero(dt > 10 * np.median(dt)) + 1
    return np.r_[0, breaks, len(t)]


def visit_evidence(t, residual, gain, support):
    """Check for correlated visit offsets and dominance by one or two visits.

    Gain is evaluated at the fitted solution without any refit. Only visits
    containing measured and predicted bright samples count toward support.
    """
    bounds = _visit_bounds(t)
    starts = bounds[:-1]
    counts = np.diff(bounds)
    sums = np.add.reduceat(np.clip(residual, -5, 5), starts) / np.sqrt(counts)
    scale = max(1.0, robust_sigma(sums)) if len(sums) >= 12 else 1.0
    bright = 2 * np.add.reduceat(support.astype(int), starts) >= counts
    gains = np.where(bright, np.add.reduceat(gain, starts), 0.0)
    return {
        "supported_visits": int(np.count_nonzero(bright & (gains > 0))),
        "leave_two_visits_out_delta_chi2": float(np.partition(gains, -2)[:-2].sum()),
        "noise_scale": scale,
    }


def _visit_trigger(t, z, config, *, trough=False):
    """Seed a broad wing from independent short visits separated by gaps.

    A scan at the within-visit cadence can otherwise mistake a single packet
    of points for the width of a multi-day event. Retain the original samples
    in every physical fit. A single visit alone cannot activate this path.
    """
    bounds = _visit_bounds(t)
    if len(bounds) < 7:
        return None
    counts = np.diff(bounds)
    if np.median(counts) > 15 or np.median(counts) < 2:
        return None
    mids = (t[bounds[:-1]] + t[bounds[1:] - 1]) / 2
    # Medians reject a bright defect. Cap the count to keep a dense visit
    # from overwhelming sparser evidence. This is only a trigger statistic.
    medians = np.array([np.median(z[i:j]) for i, j in zip(bounds, bounds[1:])])
    strength = medians * np.sqrt(np.minimum(counts, 5)) / 1.2533
    windows = _windows(mids, strength, config.min_snr, 3)
    if trough:
        return max(windows, key=lambda w: w["snr"], default=None)
    edges = [w for w in windows if w["start"] == mids[0] or w["end"] == mids[-1]]
    if not edges:
        return None
    best = max(edges, key=lambda w: w["snr"])
    # Compare both ends of the observation window. Later controls test
    # whether a step in the instrument or a trough explains the change.
    rising = best["end"] == mids[-1]
    x = medians if rising else medians[::-1]
    k = best["n_points"]
    if np.median(x[-k:]) <= np.median(x[:k]) or np.median(x[:k]) > 1:
        return None
    return {
        **best,
        "visit_count": k,
        "visit_total": len(counts),
        "edge": "rising" if rising else "falling",
        "start": t[0] if not rising else t[bounds[-1 - k]],
        "end": t[-1] if rising else t[bounds[k] - 1],
    }


def triggers(data, config):
    best, negative = [], []
    for band, ix in data.groups.items():
        if len(ix) < config.min_points:
            continue
        z = (data.f[ix] - np.median(data.f[ix])) / data.e[ix]
        visit = _visit_trigger(data.t[ix], z, config)
        for sign, out in ((1, best), (-1, negative)):
            windows = _windows(
                data.t[ix],
                sign * z,
                0.7 * config.min_snr,
                config.min_event_points,
            )
            if sign == -1 and visit and not windows:
                # Paired visits can hide a broad trough from the contiguous
                # scan as easily as they can hide a rise.
                trough = _visit_trigger(data.t[ix], -z, config, trough=True)
                if trough:
                    windows = [trough]
            if windows:
                item = {"band": band, **max(windows, key=lambda x: x["snr"])}
                if (
                    sign == 1
                    and visit
                    and visit["duration_hours"] > 3 * item["duration_hours"]
                ):
                    item["visit_seed"] = visit
                out.append(item)
            elif sign == 1 and visit:
                out.append({"band": band, **visit, "visit_seed": visit})
    return (
        max(best, key=lambda x: x["snr"], default=None),
        max(negative, key=lambda x: x["snr"], default=None),
    )


def find_anomalies(data, fit, config):
    results = []
    for band, ix in data.groups.items():
        if len(ix) < config.min_points:
            continue
        t = data.t[ix]
        dt = np.median(np.diff(t))
        max_days = max(
            (config.min_event_points + 1) * dt,
            min(fit.model["fwhm_days"], 0.3 * fit.model["t_e_days"]),
        )
        z = fit.residual[ix]
        for name, sign in (("positive", 1), ("negative", -1)):
            windows = _windows(
                t,
                sign * z,
                config.min_anomaly_snr,
                config.min_event_points,
                max_days=max_days,
                residual=True,
            )
            for result in windows:
                result.update({"band": band, "sign": name})
                for key in ("start", "end", "epoch", "peak_epoch"):
                    result[key] += data.origin
                phase = (result["epoch"] - fit.model["epoch"]) / fit.model["t_e_days"]
                result["tau"] = phase
                result["near_event"] = abs(phase) < max(2.0, fit.model["u0"])
                results.append(result)
    chosen = []
    cadence = {b: np.median(np.diff(data.t[g])) for b, g in data.groups.items()}
    for item in sorted(results, key=lambda r: -r["snr"]):
        if any(
            entry["band"] == item["band"]
            and entry["start"] <= item["end"]
            and item["start"] <= entry["end"]
            for entry in chosen
        ):
            continue
        # A broad residual often contains several adjacent winning windows.
        # Preserve the highest-scoring window and record the wider support.
        joined = next(
            (
                entry
                for entry in chosen
                if entry["sign"] == item["sign"]
                and entry["band"] == item["band"]
                and max(
                    entry["support_start"] - item["end"],
                    item["start"] - entry["support_end"],
                )
                <= 1.5 * cadence[item["band"]]
            ),
            None,
        )
        if joined is not None:
            joined["support_start"] = min(joined["support_start"], item["start"])
            joined["support_end"] = max(joined["support_end"], item["end"])
        elif len(chosen) < config.max_anomalies:
            chosen.append(
                {**item, "support_start": item["start"], "support_end": item["end"]}
            )
    return chosen


def _level_change(data, primary):
    """Common switch time, separate photometric levels in each filter."""
    group = data.groups[primary]
    t = data.t[group]
    # At least three distinct observations on each side.
    cuts = (t[2:-3] + t[3:-2]) / 2
    total = np.zeros_like(cuts)
    k = np.ones_like(cuts)
    for ix in data.groups.values():
        y = data.f[ix] - np.median(data.f[ix])
        w = data.weight[ix]
        j = np.searchsorted(data.t[ix], cuts)
        wt = _prefix(w)
        wy = _prefix(w * y)
        wt1, wt2 = wt[j], wt[-1] - wt[j]
        mean1 = np.divide(wy[j] ** 2, wt1, where=wt1 > 0, out=np.zeros_like(cuts))
        mean2 = np.divide(
            (wy[-1] - wy[j]) ** 2, wt2, where=wt2 > 0, out=np.zeros_like(cuts)
        )
        total += np.maximum(0, np.dot(w, y * y) - mean1 - mean2)
        k += 1 + ((j > 0) & (j < len(ix)))
    bic = total + k * np.log(len(data.t))
    i = int(np.argmin(bic))
    return {
        "status": "fitted",
        "epoch": data.origin + cuts[i],
        "chi2": total[i],
        "bic": bic[i],
    }


def controls(data, primary):
    """Signed slopes and a common sinusoidal frequency, with per-band amplitudes."""
    from astropy.timeseries import LombScargle

    def regress(period=None, *, quadratic=False):
        chi2 = 0.0
        npar = int(period is not None)
        shape = {}
        for band, ix in data.groups.items():
            t = data.t[ix]
            cols = [np.ones_like(t)]
            if period is None:
                cols.append(t / data.width)
                if quadratic:
                    cols.append((t / data.width) ** 2)
            else:
                phase = 2 * np.pi * t / period
                cols.extend([np.cos(phase), np.sin(phase)])
            mat = np.column_stack(cols) / data.e[ix, None]
            y = data.f[ix] / data.e[ix]
            coeff, _, rank, _ = np.linalg.lstsq(mat, y, rcond=None)
            chi2 += np.sum((mat @ coeff - y) ** 2)
            npar += rank
            if quadratic and band == primary and rank == 3 and coeff[2] > 0:
                minimum = -coeff[1] / (2 * coeff[2]) * data.width
                if t[2] < minimum < t[-3]:
                    shape["trough_epoch"] = data.origin + minimum
        return {
            "status": "fitted",
            **shape,
            "chi2": chi2,
            "bic": chi2 + npar * np.log(len(data.t)),
            "reduced_chi2": chi2 / max(1, len(data.t) - npar),
        }

    trend = regress()
    ix = data.groups[primary]
    t, f, e = data.t[ix], data.f[ix], data.e[ix]
    span = np.ptp(t)
    # At least two cycles and four samples per cycle at the median cadence.
    fmin, fmax = 2 / span, min(0.25 / np.median(np.diff(t)), 1500 / span)
    period = {"status": "insufficient_coverage"}
    if len(t) >= 16 and fmax > fmin and np.ptp(f) > 0:
        freq = np.linspace(fmin, fmax, int((fmax - fmin) * span * 6) + 2)
        with np.errstate(invalid="ignore", divide="ignore"):
            power = LombScargle(t, f, e).power(freq)
        if np.any(np.isfinite(power)):
            value = 1 / freq[np.nanargmax(power)]
            period = {**regress(value), "period_days": value, "cycles": span / value}
    return {
        "linear": trend,
        "quadratic": regress(quadratic=True),
        "periodic": period,
        "step": _level_change(data, primary),
    }


def achromaticity(data, fit):
    """Compare shared and free trajectories, always allowing different blending."""
    result = {"status": "insufficient_coverage", "bands": {}}
    m = fit.model
    if len(data.groups) == 1:
        result["status"] = "single_band"
        return result
    for b, ix in data.groups.items():
        t0, width = m["offset_days"], m["fwhm_days"]
        dt = data.t[ix] - t0
        near = np.abs(dt) < width
        if len(ix) < 12 or near.sum() < 4 or (~near).sum() < 3:
            continue
        sub = data.subset(ix)
        shared = m["bands"][b]["chi2"]
        null = sub.null[1][b]["chi2"]
        if null - shared < 36 and shared < 2 * len(ix):
            continue
        independent = fit_point(sub, t0, width, u0=m["u0"], t_e_days=m["t_e_days"])
        if m["rho"] is not None:
            independent = fit_finite(sub, independent, deep=False)
        f = independent.model
        if f["converged"]:
            result["bands"][b] = {
                "delta_chi2": max(0.0, shared - f["chi2"]),
                "epoch": f["epoch"],
                "epoch_err_days": f["epoch_err_days"],
                "t_e_days": f["t_e_days"],
                "u0": f["u0"],
            }
    if len(result["bands"]) >= 2:
        delta = sum(row["delta_chi2"] for row in result["bands"].values())
        result["delta_chi2"] = delta
        result["status"] = (
            "inconsistent" if delta > 25 * (len(result["bands"]) - 1) else "consistent"
        )
    return result


def event_noise_scale(data, fit, primary):
    """Time-averaging test for excess scatter on scales up to the event width.

    Use the largest robust block scatter across complementary cadences, never
    less than unity. Clipping protects the noise estimate against isolated
    defects and short resolved anomalies. Avoid blocks crossing gaps.
    """
    ix = data.groups[primary]
    t = data.t[ix]
    z = np.clip(fit.residual[ix], -5, 5)
    cadence = np.median(np.diff(t))
    size = min(round(fit.model["fwhm_days"] / cadence), len(t) // 6)
    gaps = _prefix(np.r_[False, np.diff(t) > 10 * cadence])
    prefix = _prefix(z)
    scale = 1.0
    for k in _sizes(3, size):
        sums = _window_sums(prefix, k)
        ok = gaps[k:] - gaps[1 : len(sums) + 1] == 0
        if ok.sum() >= 4 * k:
            scale = max(scale, robust_sigma(sums[ok]) / math.sqrt(k))
    return scale


def photometry_checks(curve, data, primary):
    """Within-band correlations only. Several measurements can share one image."""
    group = data.groups[primary]
    index = data.index[group]
    result = {}
    for key in (
        "aperture_flux",
        "raw_flux",
        "background",
        "ensemble_scale",
        "pixel_phase_scale",
        "centroid_dx",
        "centroid_dy",
        "east_arcsec",
        "north_arcsec",
    ):
        value = curve.extras.get(key)
        if value is None or value.dtype.kind not in "iuf":
            continue
        x, y = value[index], data.f[group]
        keep = np.isfinite(x)
        if keep.sum() < 8 or not np.ptp(x[keep]) or not np.ptp(y[keep]):
            continue
        result[key] = {
            "pearson_r": np.corrcoef(x[keep], y[keep])[0, 1],
            "points": int(keep.sum()),
        }
    return result
