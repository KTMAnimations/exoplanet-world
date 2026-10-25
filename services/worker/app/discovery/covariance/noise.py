"""Blind nuisance-covariance fit for the offline research benchmark."""

import time
import numpy as np
from scipy.optimize import minimize
from celerite2 import GaussianProcess, terms


def fit_noise(t, y, e, rotation_period, model="rotation"):
    """Fit a blind stationary nuisance covariance; no transit timing is accepted."""
    sigma = max(float(np.std(y)), float(np.median(e)))
    white = float(np.median(e))

    def make(theta):
        p = np.exp(theta)
        if model.startswith("rotation"):
            sr, rho, q, dq, sl, rl, jitter = p
            k = terms.RotationTerm(sigma=sr, period=rho, Q0=q, dQ=dq, f=0.5)
        else:
            sr, rho, sl, rl, jitter = p
            k = terms.SHOTerm(sigma=sr, rho=rho, Q=1.0)
        k += terms.RealTerm(a=sl**2, c=1 / rl)
        gp = GaussianProcess(k)
        gp.compute(t, diag=e**2 + jitter**2)
        return gp

    if model.startswith("rotation"):
        initial = np.log(
            [sigma, rotation_period, 2.0, 2.0, sigma / 3, 3.0, white * 0.2]
        )
        bounds = [
            (np.log(sigma * 0.001), np.log(sigma * 10)),
            (np.log(rotation_period * 0.8), np.log(rotation_period * 1.25)),
            (np.log(0.1), np.log(1000)),
            (np.log(0.1), np.log(1000)),
            (np.log(sigma * 0.001), np.log(sigma * 10)),
            (
                np.log(
                    max(0.002, 2 * np.median(np.diff(t))) if "flex" in model else 0.5
                ),
                np.log(40),
            ),
            (np.log(white * 0.001), np.log(sigma)),
        ]
    else:
        initial = np.log([sigma, rotation_period, sigma / 3, 3.0, white * 0.2])
        bounds = [
            (np.log(sigma * 0.001), np.log(sigma * 10)),
            (np.log(0.05), np.log(40)),
            (np.log(sigma * 0.001), np.log(sigma * 10)),
            (
                np.log(
                    max(0.002, 2 * np.median(np.diff(t))) if "flex" in model else 0.5
                ),
                np.log(40),
            ),
            (np.log(white * 0.001), np.log(sigma)),
        ]
    ones = np.ones(len(t))

    def objective(theta):
        try:
            gp = make(theta)
            ay = gp.apply_inverse(y)
            a1 = gp.apply_inverse(ones)
            mu = float(ones @ ay / (ones @ a1))
            value = -gp.log_likelihood(y - mu)
            return value if np.isfinite(value) else 1e100
        except (ValueError, np.linalg.LinAlgError, OverflowError):
            return 1e100

    start = time.process_time()
    result = minimize(
        objective,
        initial,
        bounds=bounds,
        method="L-BFGS-B",
        options={"maxiter": 150, "ftol": 1e-9},
    )
    if not np.isfinite(result.fun) or result.fun > 1e99:
        raise ValueError("Noise fit unavailable")
    return make(result.x), {
        "model": model,
        "success": bool(result.success),
        "message": str(result.message),
        "parameters": np.exp(result.x).tolist(),
        "nll": float(result.fun),
        "nfev": int(result.nfev),
        "cpu_seconds": time.process_time() - start,
        "bounds": np.exp(bounds).tolist(),
    }
