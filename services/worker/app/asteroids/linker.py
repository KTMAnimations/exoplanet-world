"""Conservative same-night association, not an orbit determination algorithm.

Only opaque detection IDs, exposure IDs, UTC midpoints and measured coordinates
enter this module. Catalog identities and existing tracklet IDs never do.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from itertools import combinations
import math

import numpy as np
from scipy.spatial import cKDTree


@dataclass(frozen=True)
class Limits:
    min_observations: int = 4
    min_rate: float = 2.0  # arcseconds/hour
    max_rate: float = 300.0
    match_radius: float = 2.0  # arcseconds in the tangent plane
    max_residual: float = 1.0
    max_prediction_error: float = 1.5
    min_span_minutes: float = 5.0
    max_span_minutes: float = 120.0
    min_displacement: float = 3.0
    max_detections: int = 10000
    max_exposures: int = 12
    max_seeds: int = 200000


DEFAULT_LIMITS = Limits()


def project(ra, dec, center):
    """Gnomonic projection; RA wrapping and cos(dec) are explicit."""
    a, d = np.deg2rad(ra), np.deg2rad(dec)
    a0, d0 = np.deg2rad(center)
    da = (a - a0 + np.pi) % (2 * np.pi) - np.pi
    denominator = np.sin(d0) * np.sin(d) + np.cos(d0) * np.cos(d) * np.cos(da)
    if np.any(denominator < math.cos(math.radians(5))):
        raise ValueError("Use a single field within five degrees of its center")
    factor = 180 / np.pi * 3600
    return np.column_stack((np.cos(d) * np.sin(da) / denominator,
                            (np.cos(d0) * np.sin(d) - np.sin(d0) * np.cos(d) * np.cos(da)) / denominator)) * factor


def fit(times, points):
    design = np.column_stack((np.ones(len(times)), times))
    model = np.linalg.lstsq(design, points, rcond=None)[0]
    residuals = np.linalg.norm(points - design @ model, axis=1)
    return model, residuals


def associate(detections, *, limits=DEFAULT_LIMITS):
    """Return unambiguous tracks and full rejection accounting.

    A nearest-neighbor is accepted only when it is the sole detection within
    the fixed tolerance. Conflicting tracks are all withheld for inspection,
    rather than selecting whichever candidate happens to be generated first.
    """
    settings = asdict(limits)
    empty = {"tracks": [], "limits": settings, "detections": len(detections), "ambiguous_tracks": 0}
    if not detections:
        return empty
    if len(detections) > limits.max_detections:
        raise ValueError("This field exceeds the detection limit; select a smaller field")
    keys = {"id", "exposure", "mjd_utc", "ra", "dec"}
    if any(set(d) != keys for d in detections):
        raise ValueError("Association input must contain only blind detection fields")
    if len({d["id"] for d in detections}) != len(detections):
        raise ValueError("Detection identifiers must be unique")
    data = sorted(detections, key=lambda d: (d["mjd_utc"], d["exposure"], d["id"]))
    coords = np.array([[d["ra"], d["dec"], d["mjd_utc"]] for d in data], dtype=float)
    if not np.isfinite(coords).all() or np.any((coords[:, 0] < 0) | (coords[:, 0] >= 360)) or np.any(np.abs(coords[:, 1]) > 90):
        raise ValueError("Coordinates and UTC timestamps must be finite and valid")
    center = (math.degrees(math.atan2(np.sin(np.deg2rad(coords[:, 0])).mean(), np.cos(np.deg2rad(coords[:, 0])).mean())) % 360,
              float(np.median(coords[:, 1])))
    points = project(coords[:, 0], coords[:, 1], center)
    times = (coords[:, 2] - coords[0, 2]) * 24  # small, centered hours
    groups = {}
    for i, d in enumerate(data):
        groups.setdefault(d["exposure"], []).append(i)
    frames = list(groups.values())
    if len(frames) > limits.max_exposures:
        raise ValueError("Use at most twelve exposures from one night")
    frame_times = [float(times[g[0]]) for g in frames]
    if any(np.ptp(times[g]) > 1 / 3600 for g in frames) or any(b <= a for a, b in zip(frame_times, frame_times[1:])):
        raise ValueError("Exposure midpoints must be distinct and consistent within each exposure")
    span = (times[-1] - times[0]) * 60
    if span > limits.max_span_minutes:
        raise ValueError("This is a same-night search limited to two hours, not an orbital fit")
    if len(frames) < limits.min_observations or span < limits.min_span_minutes:
        return empty
    trees = [cKDTree(points[g]) for g in frames]
    candidates = {}
    seeds = 0
    # Every possible first two occupied frames of a >=4-observation track.
    for f, g in combinations(range(len(frames) - limits.min_observations + 2), 2):
        dt = frame_times[g] - frame_times[f]
        for i in frames[f]:
            neighbors = trees[g].query_ball_point(points[i], limits.max_rate * dt + limits.match_radius)
            seeds += len(neighbors)
            if seeds > limits.max_seeds:
                raise ValueError("Too many plausible associations; use a smaller field")
            for neighbor in neighbors:
                j = frames[g][neighbor]
                velocity = (points[j] - points[i]) / dt
                if not limits.min_rate <= np.linalg.norm(velocity) <= limits.max_rate:
                    continue
                chosen = [i, j]
                for h in range(g + 1, len(frames)):
                    model, _ = fit(times[chosen], points[chosen])
                    prediction = np.array([1, frame_times[h]]) @ model
                    near = trees[h].query_ball_point(prediction, limits.match_radius)
                    if len(near) == 1:
                        chosen.append(frames[h][near[0]])
                    elif len(near) > 1:
                        # A blended or ambiguous next sighting needs review.
                        chosen = []
                        break
                if len(chosen) < limits.min_observations:
                    continue
                idx = np.array(chosen)
                elapsed = (times[idx[-1]] - times[idx[0]]) * 60
                if elapsed < limits.min_span_minutes:
                    continue
                model, residuals = fit(times[idx], points[idx])
                rate = float(np.linalg.norm(model[1]))
                if not limits.min_rate <= rate <= limits.max_rate or rate * elapsed / 60 < limits.min_displacement:
                    continue
                # Last sighting is never used to predict itself.
                held_model, _ = fit(times[idx[:-1]], points[idx[:-1]])
                error = float(np.linalg.norm(points[idx[-1]] - np.array([1, times[idx[-1]]]) @ held_model))
                if residuals.max() > limits.max_residual or error > limits.max_prediction_error:
                    continue
                key = tuple(data[k]["id"] for k in idx)
                candidates[key] = {"detection_ids": list(key), "rate_arcsec_hour": rate,
                    "rms_arcsec": float(np.sqrt(np.mean(residuals**2))), "max_residual_arcsec": float(residuals.max()),
                    "prediction_error_arcsec": error, "span_minutes": float(elapsed)}
    # A longer identical track supersedes its own subset. Other overlaps are
    # ambiguous; refusing them sacrifices recall explicitly to protect purity,
    # except that a track clearly better than every rival keeps its sightings:
    # at least two more of them and a fit no worse (within 0.05″). A bright asteroid otherwise
    # loses its whole track to a short chance alignment through a few of its points.
    sets = {k: frozenset(k) for k in candidates}
    maximal = [k for k in candidates if not any(sets[k] < s for s in sets.values())]
    uses = {}
    for k in maximal:
        for detection in k:
            uses.setdefault(detection, []).append(k)
    rivals = {k: {r for d in k for r in uses[d] if r != k} for k in maximal}
    dominant = lambda a, b: len(a) >= len(b) + 2 and candidates[a]["rms_arcsec"] <= candidates[b]["rms_arcsec"] + .05
    kept = {k for k in maximal if rivals[k] and all(dominant(k, r) for r in rivals[k])}
    ambiguous = {k for k in maximal if rivals[k] and k not in kept}
    tracks = [candidates[k] for k in maximal if k not in ambiguous]
    tracks.sort(key=lambda t: tuple(t["detection_ids"]))
    return {**empty, "tracks": tracks, "ambiguous_tracks": len(ambiguous), "seed_pairs": seeds,
            "center": list(center), "exposures": len(frames)}
