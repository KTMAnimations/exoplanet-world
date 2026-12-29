"""Bounded field checks on simultaneous, native Roman detector photometry.

These are advisory diagnostics only. No curve, uncertainty or quality flag
is modified, and no measurement is removed from the search.
"""

from __future__ import annotations

import hashlib
import heapq
import re
from collections import defaultdict

import numpy as np

from .photometry_ensemble import _leave_one_out

_MAX_SOURCES = 1024
_MAX_EXPOSURES = 1024
_MIN_STARS = 64
_MIN_OTHERS = 4
_MAD = 1.482602218505602
_DATASET = re.compile(r"r[0-9]{19}_[0-9]{4}_(wfi(?:0[1-9]|1[0-8]))_(f[0-9]{3})")


def _origin(curve):
    phot = curve.metadata.get("photometry")
    origin = curve.metadata.get("origin")
    if origin == "roman_detector_catalog" and phot == "psf_flux":
        return "catalog"
    if origin is None and phot in ("native_forced_psf", "native_forced_scene"):
        return "image"
    return None


def _priority(name):
    return int.from_bytes(
        hashlib.blake2b(
            name.encode(), digest_size=8, person=b"roman-epochs-v1"
        ).digest(),
        "big",
    )


def _summary(name, flux, err, ratios, nref):
    # A negative error is the internal sentinel for a rejected row. Zero
    # denotes an absent measurement, which does not enter any denominator.
    sources = int(np.count_nonzero(err))
    valid = int(np.count_nonzero(err > 0))
    positive = int(np.count_nonzero((err > 0) & (flux > 0)))
    estimates = ratios[np.isfinite(ratios) & (ratios > 0)]
    median = scatter = None
    if len(estimates) >= _MIN_STARS:
        median = float(np.median(estimates))
        if median > 0:
            scatter = float(_MAD * np.median(abs(estimates - median)) / median)
    _, _, detector, band = name.split("_")
    return {
        "exposure_id": name,
        "band": band.upper(),
        "detector": detector.upper(),
        "sources": sources,
        "valid": valid,
        "valid_fraction": valid / sources,
        "positive": positive,
        "positive_fraction": positive / sources,
        "reference_stars": int(nref),
        "comparisons": len(estimates),
        "median_ratio": median,
        "scatter_fraction": scatter,
        "issues": [],
    }


def _stability(data, reference):
    """Exact leave-one-out MAD about the corresponding leave-one-out median.

    Removing a finite point selects one of two middle values for even counts,
    or one of three central averages for odd counts. Omitting a missing point
    keeps the original median. Process the at most four distinct centers per
    row in blocks, avoiding a quadratic matrix of pairwise residuals.
    """
    pending = np.isfinite(reference)
    deviations = np.full_like(reference, np.nan)
    support = np.zeros(reference.shape, dtype=np.int64)
    while pending.any():
        j = pending.argmax(axis=1)[:, None]
        center = np.take_along_axis(reference, j, axis=1)
        select = pending & (reference == center)
        residuals = np.abs(data - center)
        values, _ = _leave_one_out(residuals)
        # A two-state variable can have zero MAD if just over half of the
        # other epochs sit on one plateau. Require a broader consensus.
        nearby = residuals <= 0.20 * center
        counts = nearby.sum(axis=1, keepdims=True) - nearby
        support[select] = counts[select]
        deviations[select] = values[select]
        pending[select] = False
    return deviations, support


def _compare(flux, errors, cancel):
    """Evaluate each epoch against robust stellar references in its own band."""
    ratios = np.full_like(flux, np.nan)
    references = np.zeros(flux.shape[1], dtype=np.int64)
    # Keep the sorting and leave-one-out workspaces small on long surveys.
    for start in range(0, len(flux), 32):
        if cancel:
            cancel()
        block = slice(start, start + 32)
        x, e = flux[block], errors[block]
        observed = (e > 0) & (x > 0)
        data = np.where(observed, x, np.nan)
        reference, count = _leave_one_out(data)
        noise, _ = _leave_one_out(np.where(observed, e, np.nan))
        deviation, support = _stability(data, reference)
        stable = (
            (e != 0)
            & (count + observed >= _MIN_OTHERS)
            & np.isfinite(reference)
            & (reference > 0)
            & (support >= 0.60 * count)
            & (noise <= 0.10 * reference)
            & (_MAD * deviation <= 0.10 * reference)
        )
        references += stable.sum(axis=0)
        # A missing epoch is itself evidence about retention. Four positive
        # visits establish a cohort, while each flux ratio needs four *other*
        # positive visits so a star never divides by its own measurement.
        np.divide(
            data,
            reference,
            out=ratios[block],
            where=stable & observed & (count >= _MIN_OTHERS),
        )
    return ratios, references


def _assess(rows):
    """Require a substantial effect as well as comparison-star support."""
    retained = np.array([r["positive_fraction"] for r in rows])
    scatter = np.array([r["scatter_fraction"] for r in rows], float)
    typical, counts = _leave_one_out(retained[None])
    typical_scatter, n_scatter = _leave_one_out(scatter[None])
    for i, row in enumerate(rows):
        median = row["median_ratio"]
        spread = row["scatter_fraction"]
        ref = float(typical[0, i]) if counts[0, i] >= _MIN_OTHERS else None
        scale = float(typical_scatter[0, i]) if n_scatter[0, i] >= _MIN_OTHERS else None
        row.update(
            typical_positive_fraction=ref,
            typical_scatter_fraction=scale,
            excess_scatter_fraction=(
                np.sqrt(max(0.0, spread**2 - scale**2))
                if scale is not None and spread is not None
                else None
            ),
        )
        scores = []
        fraction = row["positive_fraction"]
        if ref and ref - fraction >= 0.20 and fraction < 0.65 * ref:
            row["issues"].append("Low positive-flux retention")
            scores.append((1.0 - fraction / ref) / 0.35)
        lost = row["valid"] - row["positive"]
        if lost >= 16 and lost > 0.15 * row["valid"]:
            row["issues"].append("Many valid fluxes are nonpositive")
            scores.append(lost / row["valid"] / 0.15)
        if median is not None and spread is not None:
            floor = max(
                0.10, 5 * 1.2533 * spread * median / np.sqrt(row["comparisons"])
            )
            if abs(median - 1) > floor:
                row["issues"].append("Shift in median flux ratio")
                scores.append(abs(median - 1) / floor)
            if scale is not None and spread > max(0.08, 2.5 * scale):
                row["issues"].append("Excess field scatter")
                scores.append(spread / max(0.08, 2.5 * scale))
        if scores:
            yield max(scores), row


def _weight_share(errors, names, flagged):
    """Measure the raw inverse-variance influence of a flagged set.

    Compare like units in one detector and band. A missing or invalid sample
    contributes nothing. Normalizing errors first avoids squaring huge
    reciprocals when a calibrated uncertainty is very small.
    """
    selected = {row["exposure_id"] for _, row in flagged}
    mask = np.array([name in selected for name in names])
    valid = errors > 0
    on = valid[:, mask].sum(axis=1)
    off = valid[:, ~mask].sum(axis=1)
    both = (on > 0) & (off > 0)
    ok = valid[both]
    e = errors[both]
    scale = np.min(e, where=ok, initial=np.inf, axis=1, keepdims=True)
    w = np.divide(scale, e, out=np.zeros_like(e), where=ok) ** 2
    share = w[:, mask].sum(axis=1) / w.sum(axis=1)
    dominant = share > 0.5
    _, detector, band = names[0].rsplit("_", 2)
    return {
        "detector": detector.upper(),
        "band": band.upper(),
        "flagged_exposures": len(selected),
        "sampled_exposures": len(names),
        "only_flagged": int(((on > 0) & (off == 0)).sum()),
        "both": len(share),
        "median_flagged_points": float(np.median(on[both])) if len(share) else None,
        "median_weight_fraction": float(np.median(share)) if len(share) else None,
        "majority_weight": int(dominant.sum()),
        "majority_with_twelve_remaining": int((dominant & (off[both] >= 12)).sum()),
    }


class ExposureChecks:
    """One-pass, order-independent bottom-hash samples on both axes."""

    def __init__(self):
        self._sources = []
        self._source_ids = {}
        self._duplicates = set()
        self._frames = []
        self._slots = {}
        self._identities = set()
        self._layout = None
        self._detectors = np.zeros(_MAX_EXPOSURES, dtype=int)
        self._flux = self._errors = None
        self._min_time = np.full(_MAX_EXPOSURES, np.inf)
        self._max_time = np.full(_MAX_EXPOSURES, -np.inf)
        self._min_exp = np.full(_MAX_EXPOSURES, np.inf)
        self._max_exp = np.full(_MAX_EXPOSURES, -np.inf)
        self._truncated = False
        self._native = self._skipped = self._other = 0

    def _register(self, name):
        # A frame that leaves the retained set can never return. Its column
        # may be reused after clearing all occupancy and timing indicators.
        if name in self._slots:
            return
        priority = _priority(name)
        if len(self._slots) < _MAX_EXPOSURES:
            slot = len(self._slots)
            heapq.heappush(self._frames, (-priority, name, slot))
        else:
            self._truncated = True
            worst, old, slot = self._frames[0]
            if priority >= -worst:
                return
            heapq.heapreplace(self._frames, (-priority, name, slot))
            del self._slots[old]
            if self._errors is not None:
                self._errors[:, slot] = 0
            self._min_time[slot] = self._min_exp[slot] = np.inf
            self._max_time[slot] = self._max_exp[slot] = -np.inf
        self._slots[name] = slot
        self._detectors[slot] = int(name.split("_")[2][-2:])

    def _columns(self, ids, bands):
        if ids is None or not len(ids):
            return None
        # The native builders normally emit the same ordered exposure IDs for
        # every star. Preserve exact membership for subsets and permutations.
        if self._layout is not None:
            old, filters, mapping = self._layout
            if np.array_equal(old, ids) and np.array_equal(filters, bands):
                return mapping
        names = ids.tolist()
        if len(set(names)) != len(names):
            return None
        for name, band in zip(names, bands):
            match = _DATASET.fullmatch(name)
            if match is None or match[2].upper() != band:
                return None
        self._layout = None
        for name in names:
            self._register(name)
        columns = np.fromiter(
            (self._slots.get(name, -1) for name in names), int, count=len(names)
        )
        index = np.flatnonzero(columns >= 0)
        mapping = index, columns[index]
        # Cache only a compact representation of a validated layout, never
        # a view into a large original input or an arbitrary-width string.
        if len(ids) <= 100_000:
            self._layout = ids.astype("U36"), bands.astype("U4"), mapping
        return mapping

    def add(self, curve, valid, rank):
        origin = _origin(curve)
        if origin is None:
            self._other += 1
            return
        self._native += 1
        utc = "mjd_utc" if origin == "catalog" else "mid_mjd_utc"
        times = curve.extras.get(utc, curve.time)
        if curve.flux_kind != "direct" or times.dtype.kind not in "iuf":
            self._skipped += 1
            return
        mapping = self._columns(curve.exposure_id, curve.band)
        if mapping is None:
            self._skipped += 1
            return
        index, slots = mapping
        self._identities.add(
            (origin, "MJD_UTC" if utc in curve.extras else curve.time_system)
        )
        t = times[index]
        detector = curve.extras.get("detector")
        if detector is not None:
            if detector.dtype.kind in "iuf":
                matches = detector[index] == self._detectors[slots]
            else:
                labels = np.char.upper(detector[index].astype(str))
                matches = labels == np.char.mod("WFI%02d", self._detectors[slots])
            t = np.where(matches, t, np.nan)
        duration = np.where(valid[index], curve.exposure_s[index], np.nan)
        self._min_time[slots] = np.minimum(self._min_time[slots], t)
        self._max_time[slots] = np.maximum(self._max_time[slots], t)
        self._min_exp[slots] = np.fmin(self._min_exp[slots], duration)
        self._max_exp[slots] = np.fmax(self._max_exp[slots], duration)
        if curve.source_id in self._source_ids:
            self._duplicates.add(curve.source_id)
            return
        if len(self._sources) >= _MAX_SOURCES:
            if rank >= -self._sources[0][0]:
                return
            _, row, old = self._sources[0]
            del self._source_ids[old]
            self._duplicates.discard(old)
            heapq.heapreplace(self._sources, (-rank, row, curve.source_id))
            self._errors[row, :] = 0
        else:
            row = len(self._sources)
            heapq.heappush(self._sources, (-rank, row, curve.source_id))
            if self._errors is None:
                shape = (_MAX_SOURCES, _MAX_EXPOSURES)
                self._errors = np.zeros(shape)
                self._flux = np.zeros(shape)
        self._source_ids[curve.source_id] = row
        self._flux[row, slots] = curve.flux[index]
        self._errors[row, slots] = np.where(valid[index], curve.error[index], -1.0)

    def finish(self, cancel=None):
        if not self._native:
            return None
        limits = [
            "Advisory only. These flags do not change photometry, masks or search rankings.",
            "Coverage, blending, calibration and pointing can affect many stars together. A flag does not establish the cause.",
        ]
        sampled = len(self._sources)
        eligible = self._native - self._skipped
        partial = (
            self._truncated
            or eligible > sampled
            or self._skipped > 0
            or self._other > 0
        )
        if self._skipped or self._other:
            limits.append(
                "Only native direct-flux curves with unique matching WFI exposure IDs and filters are eligible."
            )
        if self._truncated or eligible > sampled:
            limits.append(
                "Counts and comparisons use deterministic samples of the eligible sources and exposures."
            )
        if self._duplicates:
            limits.append(
                "Repeated source IDs prevent independent comparison-star counts."
            )
        if len(self._identities) > 1:
            limits.append(
                "Different extraction origins or clocks cannot share one field comparison."
            )
        by_group = defaultdict(list)
        bad_time = 0
        if (
            len(self._identities) == 1
            and sampled >= _MIN_STARS
            and not self._duplicates
        ):
            # Barycentric arrival times legitimately differ across a WFI detector.
            tolerance = 0.5 if next(iter(self._identities))[1] == "MJD_UTC" else 5.0
            for name, i in sorted(self._slots.items()):
                dt = (self._max_time[i] - self._min_time[i]) * 86400
                if (
                    not np.isfinite(dt)
                    or dt > tolerance
                    or self._max_exp[i] - self._min_exp[i] > 0.05
                ):
                    bad_time += 1
                    continue
                _, detector, band = name.rsplit("_", 2)
                by_group[detector, band].append(name)
        if bad_time:
            limits.append(
                "Some shared exposure IDs have inconsistent detectors, times or integration lengths."
            )
        assessed = ratios_assessed = 0
        flagged = []
        weights = []
        for names in by_group.values():
            if len(names) <= _MIN_OTHERS:
                continue
            columns = [self._slots[name] for name in names]
            flux = self._flux[:sampled, columns]
            errors = self._errors[:sampled, columns]
            ratios, refs = _compare(flux, errors, cancel)
            rows = [
                _summary(name, flux[:, i], errors[:, i], ratios[:, i], refs[i])
                for i, name in enumerate(names)
                if refs[i] >= _MIN_STARS
            ]
            if len(rows) <= _MIN_OTHERS:
                continue
            assessed += len(rows)
            ratios_assessed += sum(row["median_ratio"] is not None for row in rows)
            issues = list(_assess(rows))
            if issues:
                flagged.extend(issues)
                weights.append(_weight_share(errors, names, issues))
        unassessed = len(self._slots) - assessed
        if unassessed or not assessed:
            limits.append(
                "Require five exposures in one detector and filter and 64 stable stars measured at four or more epochs."
            )
        if ratios_assessed < assessed:
            limits.append(
                "Only retention can be checked where fewer than 64 stars have positive flux and four other measurements."
            )
        partial |= bool(unassessed or ratios_assessed < assessed)
        flagged.sort(key=lambda pair: (-pair[0], pair[1]["exposure_id"]))
        return {
            "status": "unavailable"
            if not assessed
            else "partial"
            if partial
            else "measured",
            "assessed": assessed,
            "flagged": len(flagged),
            "unassessed": unassessed,
            "ratios_assessed": ratios_assessed,
            "sampled_sources": sampled,
            "skipped_sources": self._skipped,
            "other_sources": self._other,
            "inconsistent_exposures": bad_time,
            "sampling": "lowest_hash"
            if self._truncated or eligible > sampled
            else "all",
            "eligible_sources": eligible,
            "source_limit": _MAX_SOURCES,
            "sampled_exposures": len(self._slots),
            "exposure_limit": _MAX_EXPOSURES,
            "exposures_truncated": self._truncated,
            "examples": [row for _, row in flagged[:20]],
            "flagged_ids": sorted(row["exposure_id"] for _, row in flagged),
            "weight_by_field": weights,
            "limitations": limits,
        }
