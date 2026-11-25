"""Expose the selected native least-squares fit without doing another reduction."""
from contextlib import contextmanager
from functools import wraps
import json
import logging
import os
from pathlib import Path
import sys

import numpy as np


FILENAME = "quick-look.json"


def save_preview(root: Path, fit) -> None:
    # Read the complete fit before EXOTIC's final clipping mutates its arrays.
    # Never call create_fit_variables, alter priors, or sample new uncertainties.
    times, flux, error = (np.asarray(value, dtype=float) for value in
                          (fit.time, fit.detrended, fit.detrendederr))
    model_time, model_flux = (np.asarray(value, dtype=float) for value in
                              (fit.time_upsample, fit.transit_upsample))
    if (times.ndim != 1 or flux.shape != times.shape or error.shape != times.shape
            or model_time.ndim != 1 or model_flux.shape != model_time.shape
            or not 3 <= len(times) <= 20000 or not 2 <= len(model_time) <= 2000):
        raise ValueError("Incomplete preliminary light curve")
    good = np.isfinite(times) & np.isfinite(flux) & np.isfinite(error) & (error >= 0)
    model_good = np.isfinite(model_time) & np.isfinite(model_flux)
    if good.sum() < 3 or model_good.sum() < 2:
        raise ValueError("Incomplete preliminary light curve")
    start = float(times[good].min())
    if times[good].max() <= start:
        raise ValueError("Preliminary light curve has no time coverage")
    points = np.column_stack(((times[good] - start) * 24, flux[good], error[good]))
    model = np.column_stack(((model_time[model_good] - start) * 24, model_flux[model_good]))
    payload = {"version": 1, "source": "EXOTIC 4.3.1 selected least-squares fit",
               "startBjd": start, "points": points[np.argsort(points[:, 0])].tolist(),
               "model": model[np.argsort(model[:, 0])].tolist()}
    path = root / FILENAME
    temporary = path.with_suffix(".json.tmp")
    try:
        temporary.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
        temporary.replace(path)
        # EXOTIC's preliminary fit supersedes the registration display.
        (root / "quick-look.registration.json").unlink(missing_ok=True)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def quick_look(namespace, entry):
    original = namespace.get("log_info")
    if not callable(original):
        yield
        return
    published = False

    @wraps(original)
    def log_info(message, *args, **kwargs):
        nonlocal published
        result = original(message, *args, **kwargs)
        frame = sys._getframe(1)
        # This marker follows ALL aperture/comparison trials in the pinned CLI.
        # Ignore similarly named diagnostics and calls from other entry points.
        if (not published and frame.f_code is entry.__code__
                and isinstance(message, str) and message.startswith("Best Comparison Star:")):
            published = True
            try:
                root = os.environ.get("EXOPLANET_WORLD_JOB_ROOT", os.environ.get("EXORELAY_JOB_ROOT"))
                fit = frame.f_locals.get("photometry_info", {}).get("best_fit_lc")
                if root and fit is not None:
                    save_preview(Path(root), fit)
            except Exception:
                # An optional preview must never stop or change the reduction.
                logging.getLogger(__name__).warning("Quick-look preview unavailable; continuing the final fit.")
        return result

    namespace["log_info"] = log_info
    try:
        yield
    finally:
        namespace["log_info"] = original
