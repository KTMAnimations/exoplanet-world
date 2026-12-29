"""Test for periodic subpixel sensitivity on comparison stars alone."""

from __future__ import annotations

import numpy as np


def _features(x, y):
    # Reduce in detector coordinates before forming phases. Multiplying the
    # native float32 positions by 2*pi first loses subpixel precision.
    tx = 2 * np.pi * np.remainder(x, 1).astype(float)
    ty = 2 * np.pi * np.remainder(y, 1).astype(float)
    return np.sin(tx), np.cos(tx), np.sin(ty), np.cos(ty)


def log_phase(x: np.ndarray, y: np.ndarray, coefficients: np.ndarray) -> np.ndarray:
    """Evaluate per-exposure coefficients on targets or reference stars."""
    return sum(
        c * term for c, term in zip(coefficients.T, _features(x, y), strict=True)
    )


def _fit(design: np.ndarray, values: np.ndarray) -> np.ndarray | None:
    # A poorly sampled region of pixel phase offers no reliable prediction.
    if np.linalg.cond(design) > 20:
        return None
    weights = np.ones(len(values))
    for _ in range(4):
        weighted = weights[:, None] * design
        # Weak ridge on the four Fourier terms only. An intercept is needed
        # to prevent a small mean offset from tilting the fitted correction.
        normal = design.T @ weighted + np.diag([0.0, 1.0, 1.0, 1.0, 1.0])
        fit = np.linalg.solve(normal, weighted.T @ values)
        delta = np.abs(values - design @ fit)
        noise = max(1.4826 * np.median(delta), 1e-9)
        weights = 1.0 / np.maximum(1.0, delta / (1.5 * noise))
    # Bound the maximum possible effect, including unobserved phases.
    amplitude = np.hypot(fit[1], fit[2]) + np.hypot(fit[3], fit[4])
    return fit if amplitude < 0.10 else None


def fit_phase(
    x: np.ndarray, y: np.ndarray, residual: np.ndarray
) -> tuple[np.ndarray, float, float] | None:
    """Accept one exposure only when independent halves predict each other.

    Input is log flux relative to each comparison star's baseline. Return
    Fourier coefficients, held-out scatter and the ratio of held-out median
    absolute errors to those from a common zero point alone.
    """
    good = np.isfinite(x) & np.isfinite(y) & np.isfinite(residual)
    values = residual[good]
    if values.size < 80:
        return None
    design = np.column_stack((np.ones(len(values)), *_features(x[good], y[good])))
    held_out = np.empty(len(values))
    constant = np.empty(len(values))
    # The reference pool is ordered by S/N. Interleave to balance both halves.
    folds = np.arange(len(values)) % 2
    for k in (0, 1):
        test = folds == k
        train = ~test
        fit = _fit(design[train], values[train])
        if fit is None:
            return None
        constant[test] = values[test] - np.median(values[train])
        held_out[test] = values[test] - design[test] @ fit
        if np.median(np.abs(held_out[test])) >= np.median(np.abs(constant[test])):
            return None
    baseline = np.median(np.abs(constant))
    score = np.median(np.abs(held_out))
    if baseline < 1e-9 or score >= baseline * 0.90:
        return None
    fit = _fit(design, values)
    if fit is None:
        return None
    # The common intercept is estimated separately using a robust median.
    return fit[1:], float(1.4826 * score), float(score / baseline)
