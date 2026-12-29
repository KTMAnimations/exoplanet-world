"""Bounded, read-only screening for field coincidences in one Roman revision.

Timing matches are evidence for review. Correlated detector measurements are
not independent discovery tests, and a quiet comparison set cannot rule out a
blend, a local defect or an unrelated astrophysical event.
"""

from __future__ import annotations

import math
import zipfile
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree
from scipy.special import betainc

from .files import RESULT_ID, load_curve, record, source_key, source_path
from .models import json_safe

_KINDS = {"transit", "single_dip", "microlensing", "short_lens"}
_BRIGHT = {"microlensing", "short_lens"}
_MIN_REFS = 8
_FIELD_ARCSEC = 720.0
_NEAR_ARCSEC = 2.0
_ARCSEC = math.pi / 648000
_CHORD = 2 * math.sin(_ARCSEC * _FIELD_ARCSEC / 2)
_RATIOS = ((1, 1), (1, 2), (2, 1), (1, 3), (3, 1), (2, 3), (3, 2))
_PERIOD_TOL = 0.002
_MAX_CROSSINGS = 8
_MAX_PAIR_CANDIDATES = 48
_CACHE_BYTES = 64 * 1024**2


@dataclass(frozen=True)
class _Star:
    key: str
    name: str
    system: str
    xyz: tuple[float, float, float] | None


@dataclass(frozen=True)
class _Signal:
    rid: str
    star: _Star
    kind: str
    band: str
    epoch: float
    duration: float  # Days
    period: float | None
    crossings: tuple[float, ...]
    supported_cycles: frozenset[int] | None
    anomalies: tuple[tuple[float, float, int], ...]

    @property
    def bright(self):
        return self.kind in _BRIGHT


@dataclass(frozen=True)
class _Samples:
    time: np.ndarray
    flux: np.ndarray
    error: np.ndarray
    seconds: np.ndarray
    detector: np.ndarray
    ids: np.ndarray | None
    utc: np.ndarray | None

    @property
    def nbytes(self):
        return sum(v.nbytes for v in vars(self).values() if v is not None)


def _direction(row):
    if row.get("ra_deg") is None or row.get("dec_deg") is None:
        return None
    ra, dec = math.radians(row["ra_deg"]), math.radians(row["dec_deg"])
    if not math.isfinite(ra) or not -math.pi / 2 <= dec <= math.pi / 2:
        return None
    return math.cos(ra) * math.cos(dec), math.sin(ra) * math.cos(dec), math.sin(dec)


def _separation(a, b):
    if a.xyz is None or b.xyz is None:
        return None
    return 2 * math.asin(min(1, math.dist(a.xyz, b.xyz) / 2)) / _ARCSEC


def _signal(rev, row, star):
    rid = row["id"]
    # Production summary rows do not include the selected band or crossing list.
    if row.get("band") and row.get("epoch") is not None and row.get("duration_hours"):
        data = row
    else:
        _, _, item = record(rev.parent, rid)
        data = item["signal"]
    if (
        not data
        or data.get("source_id", star.name) != star.name
        or data.get("time_system", star.system) != star.system
        or data["kind"] != row["kind"]
    ):
        raise ValueError("Inconsistent signal identity.")
    band = data.get("primary_band") or data.get("band")
    epoch, duration = float(data["epoch"]), float(data["duration_hours"]) / 24
    period = float(data["period_days"]) if data["kind"] == "transit" else None
    if (
        not band
        or not np.isfinite([epoch, duration]).all()
        or duration <= 0
        or period is not None
        and (not math.isfinite(period) or period <= duration)
    ):
        raise ValueError("Invalid signal timing.")
    observed = [
        (e.get("snr") or 0, float(e["epoch"]))
        for e in data.get("events", [])
        if e.get("epoch") is not None and (e.get("points") or 0) >= 2
    ]
    # Choose crossings using only the target measurements before looking at the field.
    centers = (
        tuple(t for _, t in sorted(observed, reverse=True)[:_MAX_CROSSINGS])
        if period
        else ()
    )
    support = None
    if period and any(e.get("snr") is not None for e in data.get("events", [])):
        # A projected epoch in a gap, or a crossing without a measured dip,
        # must not establish a duplicated ephemeris on a second source.
        support = frozenset(
            round((t - epoch) / period) for snr, t in observed if snr >= 2
        )
    anomalies = []
    for a in sorted(data.get("anomalies", []), key=lambda a: -(a.get("snr") or 0))[:2]:
        width, center = a.get("duration_hours"), a.get("epoch")
        if (
            width
            and width > 0
            and center is not None
            and a.get("sign") in ("positive", "negative")
        ):
            anomalies.append((center, width / 24, 1 if a["sign"] == "positive" else -1))
    return _Signal(
        rid,
        star,
        data["kind"],
        band,
        epoch,
        duration,
        period,
        centers,
        support,
        tuple(anomalies),
    )


def _detector(curve, ix):
    values = curve.extras.get("detector")
    if values is not None and values.dtype.kind in "iuf":
        raw = values[ix]
        return np.where(np.isfinite(raw) & (raw > 0), raw, 0)
    if values is not None and values.dtype.kind in "SU":
        raw = np.char.replace(np.char.upper(values[ix].astype(str)), "WFI", "")
        return np.where(np.char.isdecimal(raw), raw, "0").astype(int)
    value = curve.source.metadata.get("detector", curve.metadata.get("detector"))
    label = str(value).upper().removeprefix("WFI")
    return np.full(len(ix), int(label) if label.isdigit() and len(label) <= 3 else 0)


def _samples(curve, band):
    flux = curve.flux if curve.reference_flux is None else curve.direct_flux
    ix = np.flatnonzero(curve.valid & (curve.band == band) & np.isfinite(flux))
    if not ix.size:
        return None
    # Ambiguous simultaneous points must not gain independent weight.
    times = curve.time[ix]
    repeated = np.diff(times) == 0
    ix = ix[~(np.r_[False, repeated] | np.r_[repeated, False])]
    if not ix.size:
        return None
    ids = curve.exposure_id[ix] if curve.exposure_id is not None else None
    if ids is not None and not np.all(ids[1:] > ids[:-1]):
        # Reused nonempty IDs cannot uniquely identify a common exposure.
        names, inverse, counts = np.unique(ids, return_inverse=True, return_counts=True)
        if names.size < len(ids):
            unambiguous = (ids == "") | (counts[inverse] == 1)
            ix, ids = ix[unambiguous], ids[unambiguous]
            if not ix.size:
                return None
    utc = curve.extras.get("mjd_utc", curve.extras.get("mid_mjd_utc"))
    if utc is not None:
        utc = np.asarray(utc[ix], float)
        if not np.isfinite(utc).all() or np.any(np.diff(utc) <= 0):
            utc = None
    return _Samples(
        curve.time[ix],
        flux[ix],
        curve.error[ix],
        curve.exposure_s[ix],
        _detector(curve, ix),
        ids,
        utc,
    )


class _Cache:
    """Bound resident reference arrays, even for long survey time series."""

    def __init__(self, rev, cancel):
        self.rev, self.cancel = rev, cancel
        self.saved = OrderedDict()
        self.bytes = 0
        self.unreadable = set()

    def get(self, star, band):
        key = (star.key, band)
        if key in self.saved:
            self.saved.move_to_end(key)
            return self.saved[key]
        if self.cancel:
            self.cancel()
        try:
            curve = load_curve(source_path(self.rev, star.key).with_suffix(".npz"))
            if curve.source_id != star.name or curve.time_system != star.system:
                raise ValueError("Inconsistent source identity or clock.")
            item = _samples(curve, band)
        except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):
            self.unreadable.add(key)
            item = None
        size = item.nbytes if item else 0
        while self.saved and (
            self.bytes + size > _CACHE_BYTES or len(self.saved) >= 2048
        ):
            old = self.saved.popitem(last=False)[1]
            if old:
                self.bytes -= old.nbytes
        if size <= _CACHE_BYTES:
            self.saved[key] = item
            self.bytes += size
        return item


def _nearest(tree, point, limit, radius):
    if tree is None:
        return []
    distance, index = tree.query(
        point, k=min(limit, tree.n), distance_upper_bound=radius
    )
    return [
        int(i)
        for d, i in zip(np.atleast_1d(distance), np.atleast_1d(index))
        if np.isfinite(d)
    ]


class _References:
    """Nearest independent sky positions, with an ID-only pool for missing astrometry."""

    def __init__(self, stars):
        self.all = sorted(stars, key=lambda s: s.key)
        self.known = [s for s in self.all if s.xyz is not None]
        self.tree = cKDTree([s.xyz for s in self.known]) if self.known else None
        self.unknown = [s for s in self.all if s.xyz is None]

    def select(self, star, limit):
        if star.xyz is None:
            pool = self.all[: limit + 1]
        else:
            ix = _nearest(self.tree, star.xyz, 3 * limit + 1, _CHORD)
            pool = [self.known[i] for i in ix] + self.unknown[:limit]
        chosen = []
        for other in pool:
            if other.key == star.key:
                continue
            if other.xyz and any(
                s.xyz and math.dist(other.xyz, s.xyz) < _NEAR_ARCSEC * _ARCSEC
                for s in [star, *chosen]
            ):
                continue
            chosen.append(other)
            if len(chosen) == limit:
                break
        return chosen


def _align(target, ix, other, system, separation):
    """One-to-one native exposure matches. Never interpolate across a gap."""
    utc = target.utc is not None and other.utc is not None
    t = (target.utc if utc else target.time)[ix]
    r = other.utc if utc else other.time
    hi = np.minimum(np.searchsorted(r, t), len(r) - 1)
    lo = np.maximum(hi - 1, 0)
    j = np.where(abs(r[lo] - t) < abs(r[hi] - t), lo, hi)
    identified = np.zeros(len(ix), dtype=bool)
    ok = np.ones(len(ix), dtype=bool)
    if target.ids is not None and other.ids is not None:
        a, b = target.ids[ix], other.ids[j]
        identified = (a != "") & (b != "")
        ok &= ~identified | (a == b)
    if separation is None:
        ok &= identified
    # Barycentric arrival times differ across the footprint. Prefer UTC midpoints
    # when present, otherwise allow the directional light-travel difference.
    tolerance = 0.05
    if system == "BJD_TDB":
        tolerance += (
            520 * _ARCSEC * (separation if separation is not None else _FIELD_ARCSEC)
        )
    seconds = np.minimum(target.seconds[ix], other.seconds[j])
    ok &= abs(target.time[ix] - other.time[j]) * 86400 <= np.minimum(
        tolerance, 0.2 * seconds
    )
    if utc:
        ok &= abs(t - r[j]) * 86400 <= 0.05
    ok &= abs(target.seconds[ix] - other.seconds[j]) <= np.maximum(0.05, 0.01 * seconds)
    a, b = target.detector[ix], other.detector[j]
    ok &= (a == b) | (a == 0) | (b == 0)
    # A single observation in a coarser reference series cannot count twice.
    valid = np.flatnonzero(ok)
    duplicate = np.diff(j[valid]) == 0
    if duplicate.any():
        ok[valid[np.r_[duplicate, False] | np.r_[False, duplicate]]] = False
    return np.flatnonzero(ok), j[ok], int(identified[ok].sum())


@dataclass(frozen=True)
class _Window:
    epoch: float
    duration: float
    sign: int
    role: str
    core: np.ndarray
    before: np.ndarray
    after: np.ndarray
    max_gap: float
    truncated: bool


def _thin(values, limit):
    if len(values) <= limit:
        return values
    return values[np.linspace(0, len(values) - 1, limit, dtype=int)]


def _windows(signal, samples):
    centers = signal.crossings
    if signal.period and not centers:
        offsets = samples.time - signal.epoch
        cycles = np.rint(offsets / signal.period)
        near = np.abs(offsets - cycles * signal.period) <= signal.duration / 2
        observed = np.unique(cycles[near])
        centers = signal.epoch + signal.period * _thin(observed, _MAX_CROSSINGS)
    entries = [
        (t, signal.duration, 1 if signal.bright else -1, "event")
        for t in (centers if signal.period else (signal.epoch,))
    ]
    entries.extend((*a, "anomaly") for a in signal.anomalies)
    windows = []
    time = samples.time
    cadence = np.median(np.diff(time)) if len(time) > 1 else 0.0
    for epoch, duration, sign, role in entries:
        radius = min(
            2.5 * duration, 0.45 * signal.period if signal.period else math.inf
        )
        start, stop = np.searchsorted(time, [epoch - radius, epoch + radius])
        if stop <= start:
            continue
        ix = np.arange(start, stop)
        center = int(np.argmin(abs(time[ix] - epoch)))
        # Keep the contiguous detector segment containing the event. A season
        # or visit break cannot act as the opposite baseline shoulder.
        max_gap = min(duration, max(5 * cadence, 0.3 * duration))
        cuts = (
            np.flatnonzero(
                (np.diff(time[ix]) > max_gap) | (np.diff(samples.detector[ix]) != 0)
            )
            + 1
        )
        edges = np.r_[0, cuts, len(ix)]
        group = np.searchsorted(cuts, center, side="right")
        ix = ix[edges[group] : edges[group + 1]]
        dt = time[ix] - epoch
        core = ix[abs(dt) <= 0.5 * duration]
        if len(core) < 2:
            continue
        left = ix[dt <= -0.8 * duration]
        right = ix[dt >= 0.8 * duration]
        selected = _thin(core, 64)
        if len(core) > 64:
            # Preserve a potential one-frame outlier inside a long event.
            extreme = core[np.argmax(sign * samples.flux[core])]
            selected = np.unique(np.r_[selected, extreme])
        windows.append(
            _Window(
                epoch,
                duration,
                sign,
                role,
                selected,
                _thin(left, 32),
                _thin(right, 32),
                max_gap,
                len(core) > 64 or len(left) > 32 or len(right) > 32,
            )
        )
    return windows


def _crosses_gap(samples, matched, max_gap):
    """Reject a discontinuous reference even when the target is well sampled."""
    if len(matched) < 2:
        return False
    span = slice(matched[0], matched[-1] + 1)
    return np.any(np.diff(samples.time[span]) > max_gap + 0.05 / 86400) or np.any(
        np.diff(samples.detector[span]) != 0
    )


def _not_tested(reason):
    return {"status": "insufficient_data", "reason": reason}


def _field_stat(values, target, tests, *, exposure=False):
    """Directional sign agreement with a conservative effect-size requirement.

    The tail area assumes independent reference signs. It is only a screening
    diagnostic, since shared calibration errors violate that assumption.
    """
    other = values[1:]
    other = other[np.isfinite(other)]
    n = len(other)
    if n < _MIN_REFS:
        return None
    same = int(np.sum(other > 0))
    center = float(np.median(other))
    scatter = 1.4826 * np.median(np.abs(other - center))
    tail = float(betainc(same, n - same + 1, 0.5)) if same else 1.0
    adjusted = min(1.0, tail * tests)
    threshold = 3.0 if exposure else 1.5
    return {
        "review": bool(
            target >= (3 if exposure else 0.25)
            and center >= threshold
            and same / n >= 0.8
            and adjusted <= 0.025
        ),
        "reference_stars": n,
        "target_directional_residual": target,
        "median_directional_residual": center,
        "reference_mad_scale": scatter,
        "agreeing_stars": same,
        "agreement_fraction": same / n,
        "nominal_sign_tail": tail,
        "nominal_adjusted_tail": adjusted,
        "trial_factor": tests,
    }


def _contrast(window, time, flux, error, tests):
    """Per-star shift relative to two local shoulders in single-sample noise units."""
    a = len(window.before)
    b = a + len(window.core)
    good = np.isfinite(flux)
    use = (
        (good[:, :a].sum(axis=1) >= 3)
        & (good[:, b:].sum(axis=1) >= 3)
        & (good[:, a:b].sum(axis=1) >= max(2, math.ceil((b - a) / 2)))
    )
    if not use[0] or int(use.sum()) <= _MIN_REFS:
        return {
            **_not_tested(
                "Too few reference stars share usable event and baseline exposures."
            ),
            "reference_stars": int(use[1:].sum()),
        }
    flux, error, good = flux[use], error[use], good[use]
    dt = time - window.epoch
    grid = np.where(good, dt, np.nan)
    lo = np.nanmedian(grid[:, :a], axis=1)
    hi = np.nanmedian(grid[:, b:], axis=1)
    y1 = np.nanmedian(flux[:, :a], axis=1)
    y2 = np.nanmedian(flux[:, b:], axis=1)
    slope = (y2 - y1) / (hi - lo)
    residual = (flux - y1[:, None]) - slope[:, None] * (dt - lo[:, None])
    wings = np.r_[0:a, b : len(time)]
    wing_values = residual[:, wings]
    dispersion = 1.4826 * np.nanmedian(
        np.abs(wing_values - np.nanmedian(wing_values, axis=1)[:, None]), axis=1
    )
    scale = np.maximum(dispersion, np.nanmedian(error[:, wings], axis=1))
    z = window.sign * residual[:, a:b] / np.maximum(error[:, a:b], scale[:, None])
    # No sqrt(N_epochs) multiplier: serially correlated samples cannot be
    # counted as independent evidence for a transit or a lens.
    median = np.nanmedian(z, axis=1)
    whole = _field_stat(median, median[0], tests)
    if whole is None:
        return {
            **_not_tested("Insufficient finite field residuals."),
            "reference_stars": 0,
        }
    # Pick just one exposure from the target, never the largest reference shift.
    peak = int(np.argmax(z[0]))
    single = _field_stat(z[:, peak], z[0, peak], tests, exposure=True)
    if single is not None:
        single["time"] = time[a + peak]
        single["core_index"] = peak
    return {
        "status": "review"
        if whole["review"] or single and single["review"]
        else "no_coincidence",
        "reference_stars": len(z) - 1,
        "window": whole,
        "target_peak": single,
    }


def _shared(signal, target, windows, references, cache, total):
    result = {
        "reference_stars": 0,
        "references_sampled": len(references),
        "sampled_source_keys": [s.key for s in references],
        "minimum_references": _MIN_REFS,
        "events": [],
        "shared_exposure_ids": 0,
        "time_only_matches": 0,
        "excluded_reference_windows": 0,
        "tested_windows": 0,
    }
    if len(references) < _MIN_REFS:
        return {
            **result,
            **_not_tested("Too few distinct comparison stars in the sampled field."),
        }
    groups = []
    for w in windows:
        entry = {
            "epoch": w.epoch,
            "role": w.role,
            "sign": "positive" if w.sign > 0 else "negative",
            "duration_hours": 24 * w.duration,
            "in_event": len(w.core),
            "before": len(w.before),
            "after": len(w.after),
            "subsampled": w.truncated,
        }
        result["events"].append(entry)
        if min(len(w.before), len(w.after)) < 3:
            entry.update(
                _not_tested(
                    "Both local baseline windows require three usable measurements."
                )
            )
            continue
        ix = np.r_[w.before, w.core, w.after]
        flux = np.full((len(references) + 1, len(ix)), np.nan)
        error = np.full_like(flux, np.nan)
        flux[0], error[0] = target.flux[ix], target.error[ix]
        groups.append((w, entry, ix, flux, error))
    if not groups:
        return {
            **result,
            **_not_tested("No event has adequate continuous sampling on both sides."),
        }
    unreadable = 0
    for k, star in enumerate(references, 1):
        other = cache.get(star, signal.band)
        if other is None:
            unreadable += int((star.key, signal.band) in cache.unreadable)
            continue
        distance = _separation(signal.star, star)
        for w, _, ix, flux, error in groups:
            a, b, by_id = _align(target, ix, other, signal.star.system, distance)
            if _crosses_gap(other, b, w.max_gap):
                result["excluded_reference_windows"] += 1
                continue
            flux[k, a] = other.flux[b]
            error[k, a] = other.error[b]
            result["shared_exposure_ids"] += by_id
            result["time_only_matches"] += len(a) - by_id
    result["unreadable_references"] = unreadable
    for w, entry, ix, flux, error in groups:
        stats = _contrast(w, target.time[ix], flux, error, 2 * total * len(windows))
        if peak := stats.get("target_peak"):
            j = w.core[peak.pop("core_index")]
            if target.ids is not None and target.ids[j]:
                peak["exposure_id"] = str(target.ids[j])
        result["reference_stars"] = max(
            result["reference_stars"], stats["reference_stars"]
        )
        entry.update(stats)
        result["tested_windows"] += int(stats["status"] != "insufficient_data")
    if result["reference_stars"] < _MIN_REFS:
        return {
            **result,
            **_not_tested("Insufficient common event and baseline coverage."),
        }
    coincident = any(r["status"] == "review" for r in result["events"])
    result.update(
        status="review" if coincident else "no_coincidence",
        reason="Same-direction field excursion."
        if coincident
        else "No strong shared excursion in the tested windows.",
    )
    return result


class _Pairs:
    """Bound queries even when thousands of signals share one aliased period."""

    def __init__(self, signals):
        self.signals = sorted(
            (s for s in signals if s.star.xyz is not None), key=lambda s: s.rid
        )
        self.tree = (
            cKDTree([s.star.xyz for s in self.signals]) if self.signals else None
        )
        self.source_count = len({s.star.key for s in self.signals})
        self.periodic = [s for s in self.signals if s.period]
        self.period_tree = (
            cKDTree([self.point(s, s.period) for s in self.periodic])
            if self.periodic
            else None
        )

    @staticmethod
    def point(signal, period):
        return (*[v / _CHORD for v in signal.star.xyz], math.log(period) / _PERIOD_TOL)

    def candidates(self, signal):
        if signal.star.xyz is None:
            return [], False
        nearby = _nearest(self.tree, signal.star.xyz, 17, _NEAR_ARCSEC * _ARCSEC)
        pool = [self.signals[i] for i in nearby]
        capped = len(pool) == 17
        if signal.period:
            for num, den in _RATIOS:
                point = self.point(signal, signal.period * num / den)
                ix = _nearest(self.period_tree, point, 12, 1.42)
                capped |= len(ix) == 12
                pool.extend(self.periodic[i] for i in ix)
        distinct = {
            s.rid: s
            for s in pool
            if s.star.key != signal.star.key
            and _separation(signal.star, s.star) <= _FIELD_ARCSEC
        }
        ordered = sorted(
            distinct.values(), key=lambda s: (_separation(signal.star, s.star), s.rid)
        )
        return ordered[:_MAX_PAIR_CANDIDATES], capped or len(
            ordered
        ) > _MAX_PAIR_CANDIDATES


def _coincidence(signal, other, target, windows, cache):
    distance = _separation(signal.star, other.star)
    near = distance <= _NEAR_ARCSEC
    periodic = bool(signal.period and other.period)
    if not periodic and not near:
        return None
    if not 1 / 3 <= signal.duration / other.duration <= 3:
        return None
    ratio = None
    if periodic:
        ratio = next(
            (
                (m, n)
                for m, n in _RATIOS
                if abs(other.period / signal.period * n / m - 1) <= _PERIOD_TOL
            ),
            None,
        )
        if not ratio:
            return None
    counterpart = None
    events, exposures = set(), 0
    drifts = []
    for w in windows:
        if w.role != "event":
            continue
        k = round((w.epoch - other.epoch) / other.period) if other.period else 0
        if (
            signal.supported_cycles is not None
            and round((w.epoch - signal.epoch) / signal.period)
            not in signal.supported_cycles
        ):
            continue
        if other.supported_cycles is not None and k not in other.supported_cycles:
            continue
        center = other.epoch + k * (other.period or 0)
        delta = abs(w.epoch - center)
        if k in events or delta > 0.35 * min(signal.duration, other.duration):
            continue
        if counterpart is None:
            counterpart = cache.get(other.star, other.band)
            if counterpart is None:
                return None
        _, b, _ = _align(target, w.core, counterpart, signal.star.system, distance)
        if _crosses_gap(counterpart, b, w.max_gap):
            continue
        count = int(np.sum(np.abs(counterpart.time[b] - center) <= other.duration / 2))
        if count >= (2 if periodic else 3):
            events.add(k)
            exposures += count
            drifts.append(delta)
    if len(events) < (2 if periodic else 1):
        return None
    return {
        "result_id": other.rid,
        "source_id": other.star.name,
        "nearby": near,
        "separation_arcsec": distance,
        "period_ratio": ratio,
        "relation": ("same_period" if ratio == (1, 1) else "period_alias")
        if periodic
        else "shared_window",
        "shared_events": len(events),
        "shared_exposures": exposures,
        "maximum_epoch_difference_hours": 24 * max(drifts),
    }


def _ephemerides(signal, target, windows, pairs, cache):
    result = {"matches": [], "nearby_count": 0, "independent_distant_matches": 0}
    if not signal.star.xyz:
        return {
            **result,
            **_not_tested(
                "Missing target coordinates for comparison with neighboring signals."
            ),
        }
    if pairs.source_count < 2:
        return {
            **result,
            **_not_tested(
                "No other positioned detection shares this clock, filter and event direction."
            ),
        }
    candidates, capped = pairs.candidates(signal)
    result.update(candidates_checked=len(candidates), candidate_limit_reached=capped)
    distant = []
    seen = set()
    for other in candidates:
        if other.star.key in seen:
            continue
        info = _coincidence(signal, other, target, windows, cache)
        if info is None:
            continue
        seen.add(other.star.key)
        if info["nearby"]:
            result["nearby_count"] += 1
        elif all(_separation(other.star, s) > _NEAR_ARCSEC for s in distant):
            distant.append(other.star)
        if len(result["matches"]) < 8:
            result["matches"].append(info)
    result["independent_distant_matches"] = len(distant)
    result["matched_sources"] = len(seen)
    result["unreadable_candidates"] = sum(
        (other.star.key, other.band) in cache.unreadable for other in candidates
    )
    if candidates and result["unreadable_candidates"] == len(candidates):
        return {**result, **_not_tested("No matching candidate record could be read.")}
    review = result["nearby_count"] > 0 or len(distant) >= 2
    result.update(
        status="review" if review else "no_coincidence",
        reason="Overlapping event windows on other sources."
        if review
        else "No nearby or repeated field timing match in the tested sample.",
    )
    return result


def _unavailable(row, reason):
    return {
        "status": "insufficient_data",
        "flags": [],
        "band": row.get("band"),
        "time_system": row.get("time_system"),
        "shared_exposures": {**_not_tested(reason), "reference_stars": 0},
        "ephemerides": {**_not_tested(reason), "matches": []},
        "limitations": [reason],
    }


def vet_field(
    rev: Path, rows: list[dict], *, cancel=None, max_references: int = 64
) -> dict:
    """Return review-only evidence for detected result IDs in one completed search.

    Rows and cached records are never modified. The caller owns persistence.
    """
    if type(max_references) is not int or not _MIN_REFS <= max_references <= 256:
        raise ValueError("Choose 8 to 256 field reference stars.")
    if cancel:
        cancel()
    if not any(row.get("kind") in _KINDS for row in rows):
        return {}
    rev = Path(rev)
    reports = {}
    stars = defaultdict(dict)
    groups = defaultdict(list)
    detections = []
    for i, row in enumerate(rows):
        if cancel and i % 128 == 0:
            cancel()
        if row.get("kind") == "failed":
            continue
        rid = row["id"]
        if (
            not RESULT_ID.fullmatch(rid)
            or rev.name != "r" + rid[:6]
            or rid[6:22] != source_key(row["source_id"])
        ):
            raise ValueError(
                "A field comparison requires source and result IDs from one revision."
            )
        star = _Star(rid[6:22], row["source_id"], row["time_system"], _direction(row))
        if row.get("usable", 8) >= 8:
            stars[star.system][star.key] = star
        if row["kind"] not in _KINDS:
            continue
        try:
            signal = _signal(rev, row, star)
        except (OSError, ValueError, KeyError, TypeError, EOFError):
            reports[rid] = _unavailable(
                row, "Signal timing or filter record is unavailable."
            )
            continue
        key = (star.system, signal.band, signal.bright)
        groups[key].append(signal)
        detections.append((signal, key))
    if not detections:
        return reports
    fields = {
        system: _References(list(values.values())) for system, values in stars.items()
    }
    pairs = {key: _Pairs(items) for key, items in groups.items()}
    cache = _Cache(rev, cancel)
    for signal, key in detections:
        if cancel:
            cancel()
        target = cache.get(signal.star, signal.band)
        windows = _windows(signal, target) if target is not None else []
        details = {"band": signal.band, "time_system": signal.star.system}
        if not windows:
            reason = (
                "The target measurements could not be read or verified."
                if (signal.star.key, signal.band) in cache.unreadable
                else "Insufficient valid exposures in the reported event window."
            )
            reports[signal.rid] = _unavailable(details, reason)
            continue
        field = fields.get(signal.star.system)
        refs = field.select(signal.star, max_references) if field else []
        shared = _shared(signal, target, windows, refs, cache, len(detections))
        timing = _ephemerides(signal, target, windows, pairs[key], cache)
        flags = []
        if shared["status"] == "review":
            flags.append(
                "Other stars shift in the same direction during the event. Inspect shared exposures and calibration."
            )
        if timing["nearby_count"]:
            flags.append(
                "A nearby source has coincident timing. Check blending and difference images."
            )
        if timing["independent_distant_matches"] >= 2:
            flags.append(
                "Multiple separated stars share this ephemeris or a harmonic. Check observing cadence and systematics."
            )
        limitations = [
            "Reference stars can share calibration errors. Sign-tail estimates are nominal."
        ]
        if shared["status"] == "insufficient_data":
            limitations.append(shared["reason"])
        elif shared["tested_windows"] < len(windows):
            limitations.append(
                f"Only {shared['tested_windows']} of {len(windows)} windows had enough comparison data."
            )
        if signal.star.xyz is None or any(s.xyz is None for s in refs):
            limitations.append(
                "Missing positions prevent full neighbor exclusion. Unpositioned comparisons require matching exposure IDs."
            )
        if timing.get("candidate_limit_reached"):
            limitations.append(
                "The matching candidate list was capped in this crowded field."
            )
        if shared.get("unreadable_references") or timing.get("unreadable_candidates"):
            limitations.append("Some comparison records could not be read or verified.")
        reports[signal.rid] = {
            **details,
            "status": "review" if flags else shared["status"],
            "flags": flags,
            "shared_exposures": shared,
            "ephemerides": timing,
            "limitations": limitations,
        }
    return json_safe(reports)
