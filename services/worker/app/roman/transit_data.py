"""Band selection, robust baseline normalization and transit-window measurements."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.ndimage import median_filter

from .models import LightCurve
from .transit_fit import SECONDS, phase_time, trapezoid


@dataclass(frozen=True)
class Samples:
    time: np.ndarray
    raw: np.ndarray
    error: np.ndarray
    exposure: np.ndarray
    index: np.ndarray
    band: str

    def subset(self, keep):
        return Samples(
            self.time[keep],
            self.raw[keep],
            self.error[keep],
            self.exposure[keep],
            self.index[keep],
            self.band,
        )


def select_samples(curve: LightCurve, preferred: str, *, strict=False):
    raw = curve.direct_flux
    valid = curve.valid & np.isfinite(raw)
    labels, sizes = np.unique(curve.band[valid], return_counts=True)
    counts = {str(b): int(n) for b, n in zip(labels, sizes)}
    band = preferred
    if not strict and counts:
        largest = max(counts, key=counts.get)
        if counts.get(band, 0) < min(counts[largest], 20):
            band = largest
    ix = np.flatnonzero(valid & (curve.band == band))
    # Same-filter measurements at identical times do not represent distinct crossings.
    if len(ix) and np.any(np.diff(curve.time[ix]) == 0):
        ix = ix[np.lexsort((curve.error[ix], curve.time[ix]))]
        ix = ix[np.r_[True, np.diff(curve.time[ix]) > 0]]
    samples = Samples(
        curve.time[ix],
        raw[ix],
        curve.error[ix],
        curve.exposure_s[ix] / SECONDS,
        ix,
        band,
    )
    audit = {
        "band": band,
        "usable_by_band": counts,
        "rows": len(raw),
        "usable": len(ix),
        "invalid": int((~valid).sum()),
        "repeated_times": counts.get(band, 0) - len(ix),
    }
    return samples, audit


def _mad(array):
    return 1.4826022185 * np.median(np.abs(array - np.median(array)))


def bright_excursions(s: Samples):
    """Isolate exceptional positive pulses before a smoother creates negative wings."""
    n = len(s.time)
    mask = np.zeros(n, bool)
    if n < 12:
        return mask
    lower, level = np.quantile(s.raw, [0.1, 0.5])
    sigma = max(np.median(s.error), _mad(np.diff(s.raw)) / np.sqrt(2.0))
    # A sustained extreme high state, asymmetric about the typical level,
    # is not evidence of a transit. Keep its wings out of the baseline model.
    smooth = median_filter(s.raw, size=5, mode="nearest")
    high = smooth > level + max(12.0 * sigma, 4.5 * (level - lower))
    if not high.any():
        return mask
    # For a broad brightening the median may itself be magnified. Estimate
    # quiescence from the lower tail, but never below the measured lower decile.
    tail = smooth > min(level + 2.5 * sigma, lower + 4.0 * sigma)
    idx = np.flatnonzero(tail)
    if not len(idx):
        return mask
    # A missing visit can split a smooth, still-elevated wing in two. Continue
    # across such interruptions only if both endpoints remain in the high state.
    gap = min(2.0, max(0.5, 6.0 * np.median(np.diff(s.time))))
    breaks = (np.diff(idx) > 4) | (np.diff(s.time[idx]) > gap)
    for group in np.split(idx, np.flatnonzero(breaks) + 1):
        if high[group].any() and len(group) >= 2:
            mask[group[0] : group[-1] + 1] = True
    return mask


def sums(values, start, stop):
    acc = np.concatenate(([0.0], np.cumsum(values, dtype=float)))
    return acc[stop] - acc[start]


def _local_line(t, y, e, usable, half_width):
    """Robust local linear regression using sliding sufficient statistics."""
    fallback = np.median(y[usable])
    if len(t) < 9 or usable.sum() < 6:
        return np.full_like(t, fallback)
    # Keep the coordinates small when solving centered normal equations.
    x = (t - np.mean(t)) / half_width
    lo, hi = np.searchsorted(x, x - 1.0), np.searchsorted(x, x + 1.0, side="right")
    prior = usable * (np.median(e) / e) ** 2
    w = prior
    for _ in range(4):
        sw = sums(w, lo, hi)
        sx = sums(w * x, lo, hi)
        sy = sums(w * y, lo, hi)
        inv = 1.0 / np.maximum(sw, 1e-20)
        dx = x - sx * inv
        var = sums(w * x * x, lo, hi) - sx * sx * inv
        cov = sums(w * x * y, lo, hi) - sx * sy * inv
        supported = (sums(w > 0.0, lo, hi) >= 5) & (sw > 1e-10)
        trend = np.where(supported, sy * inv, fallback)
        # Avoid noisy extrapolations at a gap or a window edge.
        slope = np.divide(
            cov,
            var,
            out=np.zeros_like(t),
            where=supported & (var > 1e-7 * sw) & (dx**2 * sw <= 4.0 * var),
        )
        trend += slope * dx
        r = (y - trend) / e
        scale = max(1.0, _mad(r[usable]))
        robust = np.maximum(0.0, 1.0 - (r / (4.685 * scale)) ** 2) ** 2
        w = prior * robust
    return trend


def normalize(s: Samples, masked=None, *, half_width=0.55):
    """Clip residuals in the baseline fit only. Preserve every measured dip."""
    n = len(s.time)
    if n < 2:
        raise ValueError("Insufficient measurements to normalize a light curve.")
    usable = np.ones(n, bool) if masked is None else ~masked
    if usable.sum() < 2:
        raise ValueError("Insufficient out-of-event measurements.")
    level = np.median(s.raw[usable])
    if level <= 0:
        raise ValueError("A positive measured baseline is required for relative flux.")
    y = s.raw / level
    e = np.maximum(s.error / level, max(1e-12, 0.2 * np.median(s.error) / level))
    dt = np.diff(s.time)
    gap = min(2.0, max(0.35, 6.0 * np.median(dt)))
    pairs = (dt < gap) & usable[1:] & usable[:-1]
    scale = 1.0
    if pairs.sum() >= 10:
        first_differences = np.diff(y) / np.hypot(e[1:], e[:-1])
        scale = max(1.0, _mad(first_differences[pairs]))
        e *= scale
    # Short, unsupported visits retain the global normalization. No smoothing
    # kernel uses data from both sides of a break between visits or seasons.
    edges = np.r_[0, np.flatnonzero(dt > gap) + 1, n]
    trend = np.ones(n)
    for start, stop in zip(edges[:-1], edges[1:]):
        if stop - start < 5:
            continue
        sl = slice(start, stop)
        if usable[sl].sum() >= 3:
            trend[sl] = _local_line(s.time[sl], y[sl], e[sl], usable[sl], half_width)
    if np.any(~np.isfinite(trend)) or np.any(trend <= 0):
        raise ValueError("The estimated baseline is nonpositive or nonfinite.")
    return (
        y / trend,
        e / trend,
        trend * level,
        {
            "error_scale": scale,
            "segments": len(edges) - 1,
            "gap_days": gap,
            "trend_half_width_days": half_width,
        },
    )


def signal_window(s: Samples, signal, margin=0.72):
    duration = signal["duration_hours"] / 24.0
    dt = phase_time(s.time, signal["epoch"], signal.get("period_days"))
    return abs(dt) <= margin * duration + s.exposure * 0.5


def transit_series(curve: LightCurve, signal: dict | None = None):
    """Return the selected, detrended native-cadence observations for plotting."""
    s, _ = select_samples(
        curve, signal["band"] if signal else "F146", strict=bool(signal)
    )
    if signal and signal.get("excluded_bright_points"):
        s = s.subset(~bright_excursions(s))
    mask = np.zeros(len(s.time), bool)
    model = np.ones(len(s.time))
    width = 0.55
    if signal:
        mask = signal_window(s, signal)
        for older in signal.get("previous_windows", []):
            mask |= signal_window(s, older)
        width = signal.get("trend_half_width_days", 1.0)
        shape = signal.get("fits", {}).get("trapezoid", {})
        model = shape.get("baseline", 1.0) - shape.get(
            "depth", signal["depth"]
        ) * trapezoid(
            s.time,
            s.exposure,
            signal["epoch"],
            signal.get("period_days"),
            signal["duration_hours"] / 24.0,
            shape.get("ingress_fraction", 0.06),
        )
    y, e, trend, _ = normalize(s, mask, half_width=width)
    return {
        "time": s.time,
        "flux": y,
        "error": e,
        "trend": trend,
        "model": model,
        "index": s.index,
    }


def red_factor(t, y, e, outside, duration):
    """Compare duration-scale bin residuals to their formal white-noise errors."""
    tt, yy, ee = t[outside], y[outside], e[outside]
    factors = []
    n_bins = 0
    if len(tt) >= 16:
        for offset in (0.0, 0.5):
            bins = np.floor((tt - tt[0]) / duration + offset)
            start = np.r_[0, np.flatnonzero(np.diff(bins)) + 1]
            w = 1.0 / ee**2
            sumw = np.add.reduceat(w, start)
            residual = np.add.reduceat(w * (yy - np.median(yy)), start) / np.sqrt(sumw)
            good = np.diff(np.r_[start, len(tt)]) >= 2
            n_bins = max(n_bins, int(good.sum()))
            if good.sum() >= 8:
                z = residual[good] - np.median(residual[good])
                mad = float(_mad(z))
                # The MAD alone can miss excess dispersion in the tails.
                # A bounded RMS guards against underestimating this variance.
                rms = np.sqrt(np.mean(np.minimum(z**2, (3.5 * max(1.0, mad)) ** 2)))
                factors.append(max(mad, rms))
    return max(1.0, *factors) if factors else 1.0, n_bins


def contrast(y, e, inside, outside, factor, profile):
    """A weighted depth and uncertainty between two disjoint windows."""
    if inside.sum() < 2 or outside.sum() < 4:
        return None, None
    wi, wo = 1.0 / e[inside] ** 2, 1.0 / e[outside] ** 2
    level = np.average(y[outside], weights=wo)
    unit = profile[inside]
    weight = np.sum(wi * unit**2)
    scale = np.sum(wi * unit) / weight
    depth = np.sum(wi * unit * (level - y[inside])) / weight
    return depth, factor * np.sqrt(1.0 / weight + scale**2 / wo.sum())


def event_depths(t, y, e, exp, epoch, period, duration, factor, ingress=None):
    """Measure observed cycles only, including weak and bright crossings."""
    offset = phase_time(t, epoch, period)
    # Use an exposure-integrated matched filter after fitting contacts. This
    # prevents phase-dependent sampling of ingress from masquerading as depth
    # variations, especially for sparse or long-cadence data.
    profile = (
        None if ingress is None else trapezoid(t, exp, epoch, period, duration, ingress)
    )
    inside = abs(offset) <= 0.42 * duration if profile is None else profile >= 0.2
    outside = abs(offset) > 0.67 * duration + exp * 0.5
    if outside.sum() < 5 or inside.sum() < 2:
        return [], inside, outside
    cycles = (
        np.rint((t - epoch) / period).astype(np.int64)
        if period
        else np.zeros(len(t), int)
    )
    index = np.flatnonzero(inside)
    splits = np.flatnonzero(np.diff(cycles[index])) + 1
    w = 1.0 / e**2
    # Suppress isolated non-transit extremes in the common baseline estimate.
    med = np.median(y[outside])
    quiet = outside & (abs(y - med) < 5.0 * e * factor)
    if quiet.sum() < 5:
        return [], inside, outside
    level = np.average(y[quiet], weights=w[quiet])
    level_var = 1.0 / w[quiet].sum()
    events = []
    for idx in np.split(index, splits):
        if len(idx) < 2:
            continue
        k = int(cycles[idx[0]])
        center = epoch + k * (period or 0.0)
        template = 1.0 if profile is None else profile[idx]
        weights = w[idx] * template**2
        flux = y[idx]
        contributions = w[idx] * template * (level - flux)
        d = contributions.sum() / weights.sum()
        baseline_leverage = np.sum(w[idx] * template) / weights.sum()
        err = factor * np.sqrt(1.0 / weights.sum() + level_var * baseline_leverage**2)
        # Removing the single most negative weighted sample catches cosmic
        # rays and isolated bad pixels without requiring flat event bottoms.
        j = np.argmax(contributions)
        rest_weight = weights.sum() - weights[j]
        rest = (
            (contributions.sum() - contributions[j])
            / np.sqrt(max(rest_weight, 1e-15))
            / factor
        )
        events.append(
            {
                "cycle": k,
                "epoch": center,
                "points": len(idx),
                "depth": d,
                "depth_err": err,
                "snr": d / err,
                "snr_without_deepest_point": rest,
                "span_hours": 24.0 * (t[idx[-1]] - t[idx[0]]),
                "bracketed": bool(t[idx[0]] <= center <= t[idx[-1]]),
            }
        )
    return events, inside, outside


def depth_summary(events):
    """Depth statistics using the independent observed event windows."""
    if not events:
        return {"depth": None, "depth_err": None, "snr": None}
    w = np.array([1.0 / item["depth_err"] ** 2 for item in events])
    d = np.array([item["depth"] for item in events])
    err = 1.0 / np.sqrt(w.sum())
    depth = np.average(d, weights=w)
    return {"depth": depth, "depth_err": err, "snr": depth / err}
