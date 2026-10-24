"""Deterministic synthetic sparse photometry; never described as Rubin accuracy."""
from __future__ import annotations

import numpy as np

from .benchmark import stable_seed
from .science import Curve, TIME_OFFSET, inject


def demo_curve(host="synthetic-0", seed=1729):
    rng = np.random.default_rng(stable_seed(seed, "fixture", host))
    # Gaps between nights and irregular filter changes, including nights missed.
    nights = np.sort(rng.choice(np.arange(30), 24, replace=False))
    t = np.sort(np.concatenate([night + rng.uniform(.1, .4, 28) for night in nights]))
    bands = rng.choice(list("griz"), len(t))
    baselines = {"g": 60000., "r": 100000., "i": 140000., "z": 170000.}
    baseline = np.array([baselines[b] for b in bands])
    error = baseline * rng.uniform(.001, .004, len(t))
    # A small same-night offset tests that correlated measurements are not being
    # confused with independent Gaussian errors.
    night_offsets = rng.normal(0, .0006, 30)
    flux = baseline + rng.normal(size=len(t)) * error + baseline * night_offsets[np.floor(t).astype(int)]
    return Curve(t + 2460900 - TIME_OFFSET, flux, error, bands, rng.choice([15., 30., 38.], len(t)),
                 np.array([str(700000000000000000 + i) for i in range(len(t))]),
                 t + 60900., {"synthetic": True, "fixture": "irregular-night-multiband-v1", "host": host,
                             "time_note": "Synthetic BJD and native MJD are independent fixture coordinates, not a timing validation"})


def demo_truth():
    return {"period": 2.713, "epoch_bjd_tdb": 2460900.27, "duration_hours": 2.4,
            "depth_ppm": 16000., "impact": .3, "reference": "Synthetic regression fixture"}


def demo_planet(host="synthetic-positive", seed=1729):
    return inject(demo_curve(host, seed), demo_truth())
