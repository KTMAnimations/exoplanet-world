"""Crowding and host attribution tests in a small, explicitly synthetic field."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np

from .models import Source
from .photometry_psf import inject_frame

_TARGET = np.array([48.1, 47.8])
_NEIGHBOR = _TARGET + [3.0, -1.0]
_COUNTS = 350_000.0
_SCENES = (
    ("target_eclipse", 0.04, 0.0, "consistent"),
    ("neighbor_eclipse", 0.0, 0.20, "off_target"),
    ("target_brightening", -0.04, 0.0, "consistent"),
    ("constant_field", 0.0, 0.0, "unresolved"),
)


@dataclass(frozen=True)
class _Frame:
    data: np.ndarray
    err: np.ndarray
    dq: np.ndarray
    shift: np.ndarray
    mid_mjd_utc: float
    provenance: dict = field(default_factory=lambda: {"data_kind": "synthetic"})
    filter: str = "F146"
    detector: str = "WFI06"
    exposure_s: float = 66.0
    unit: str = "electron"

    @property
    def usable(self):
        return self.dq == 0

    def world_to_pixel(self, ra, dec):
        return (
            (np.asarray(ra) - 270) * 3600 / 0.11 + self.shift[0],
            (np.asarray(dec) + 30) * 3600 / 0.11 + self.shift[1],
        )

    def pixel_to_world(self, x, y):
        return (
            270 + (np.asarray(x) - self.shift[0]) * 0.11 / 3600,
            -30 + (np.asarray(y) - self.shift[1]) * 0.11 / 3600,
        )


def _field(seed):
    rng = np.random.default_rng([seed, 0, 2])
    grid = np.arange(12, 85, 18)
    other = np.array([(x, y) for x in grid for y in grid if (x, y) != (48, 48)])
    xy = np.vstack([_TARGET, _NEIGHBOR, other + rng.uniform(-0.4, 0.4, other.shape)])
    counts = np.r_[_COUNTS, 0.2 * _COUNTS, rng.uniform(60_000, 240_000, len(other))]
    sources = [
        Source(
            f"sim-{i}",
            270 + x * 0.11 / 3600,
            -30 + y * 0.11 / 3600,
            {"synthetic": True},
        )
        for i, (x, y) in enumerate(xy)
    ]
    return xy, counts, sources


def _scene(rng, index, xy, counts, target_depth, neighbor_depth):
    image = np.full((96, 96), 1300.0)
    shift = rng.uniform(-0.48, 0.48, 2)
    factor = rng.uniform(0.99, 1.01)
    sigma = rng.uniform(0.68, 0.73)
    dq = np.zeros_like(image, dtype=np.uint32)
    dq[18, 18] = 1
    frame = _Frame(image, image, dq, shift, 61448.0 + index * 12.1 / 1440)
    flux = counts * factor
    if 6 <= index < 14:
        flux[:2] *= [1 - target_depth, 1 - neighbor_depth]
    for (x, y), value in zip(xy + shift, flux):
        frame = inject_frame(frame, x=x, y=y, flux=value, sigma_px=sigma)
    # Sample the source, neighbors and sky together. Errors reflect expected
    # Poisson variance plus independent read noise in the same electron units.
    noisy = rng.poisson(frame.data) + rng.normal(0, 8, image.shape)
    noisy[18, 18] += 200_000
    return replace(frame, data=noisy, err=np.sqrt(frame.data + 8**2))


def _depth(curve, event):
    inside = np.isin(curve.exposure_id, list(event))
    levels = []
    for selector in (inside, ~inside):
        use = curve.valid & selector
        if not np.any(use):
            return {"depth": None, "error": None, "valid": int(curve.valid.sum())}
        weights = curve.error[use] ** -2
        level = np.average(curve.flux[use], weights=weights)
        levels.append((level, 1 / np.sqrt(weights.sum())))
    (low, low_err), (high, high_err) = levels
    if high <= 0:
        return {"depth": None, "error": None, "valid": int(curve.valid.sum())}
    return {
        "depth": 1 - low / high,
        "error": np.hypot(low_err, low * high_err / high) / high,
        "valid": int(curve.valid.sum()),
    }


def pixel_challenges(*, seed=1420, cancel=None, progress=None) -> list[dict]:
    """Run real extraction, ensemble correction and difference-image localization."""
    from .photometry import build_curves, detect_sources, extract_frame, localize

    xy, counts, sources = _field(seed)
    results = []
    for number, (label, target, neighbor, expected) in enumerate(_SCENES):
        if progress:
            progress(f"Image trial {number + 1} of {len(_SCENES)} ({label})")
        rng = np.random.default_rng([seed, number + 1, 2])
        measures, event = [], set()
        blind, blind_id = [], None
        for i in range(20):
            if cancel:
                cancel()
            frame = _scene(rng, i, xy, counts, target, neighbor)
            if i == 0:
                detected = detect_sources(frame, limit=100)
                positions = np.array(
                    [frame.world_to_pixel(s.ra_deg, s.dec_deg) for s in detected]
                ).reshape(-1, 2)
                offsets = np.linalg.norm(positions - (_TARGET + frame.shift), axis=1)
                nearby = np.linalg.norm(positions - (_NEIGHBOR + frame.shift), axis=1)
                nearest = min(offsets, default=None)
                if neighbor and nearest is not None and nearest < 0.5:
                    blind_id = detected[np.argmin(offsets)].source_id
            exposure_id = f"sim-{number}-{i}"
            if 6 <= i < 14:
                event.add(exposure_id)
            measures.append(extract_frame(frame, sources, exposure_id=exposure_id))
            if blind_id:
                blind.append(extract_frame(frame, detected, exposure_id=exposure_id))
        curves = {c.source_id: c for c in build_curves(measures, sources)}
        source_id = sources[0].source_id
        localization = localize(measures, source_id, event, brightening=target < 0)
        results.append(
            {
                "scenario": label,
                "data_kind": "synthetic",
                "expected_status": expected,
                "localization_matches": localization["status"] == expected,
                "localization": localization,
                "target_depth": target,
                "neighbor_depth": neighbor,
                "combined_depth": (target + 0.2 * neighbor) / 1.2,
                "target_measured": _depth(curves[source_id], event),
                "neighbor_measured": _depth(curves[sources[1].source_id], event),
                "separation_px": np.linalg.norm(_TARGET - _NEIGHBOR),
                "field_sources": len(sources),
                "detected_sources": len(detected),
                "nearest_detection_px": nearest,
                "neighbor_nearest_detection_px": min(nearby, default=None),
            }
        )
        if blind_id:
            candidate = next(
                c for c in build_curves(blind, detected) if c.source_id == blind_id
            )
            results[-1]["blind_target_measured"] = _depth(candidate, event)
            results[-1]["blind_localization"] = localize(blind, blind_id, event)
    return results
