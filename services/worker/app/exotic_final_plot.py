"""Draw EXOTIC's final model curve at the phases of the times it was computed for.

EXOTIC 4.3.1 computes the high-resolution model on an even grid from the first
to the last observation time, then plots it against an even grid from the
smallest to the largest folded phase. When an observation crosses EXOTIC's
-0.25/0.75 fold, as a long observation of an ultra-short-period planet can,
the model is stretched across the whole orbit and shows a transit where there
is no data. The fit, its values and the AAVSO report are unchanged.
"""
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

import numpy as np


def model_phases(times, period, tmid):
    # EXOTIC's get_phase, broken where the fold wraps so no line joins the ends.
    phase = (np.asarray(times, dtype=float) - tmid + 0.25 * period) / period % 1 - 0.25
    wraps_at = np.flatnonzero(np.diff(phase) < 0) + 1
    return np.insert(phase, wraps_at, np.nan), wraps_at


def plot_final_lightcurve(fit, high_res, targ_name, save, date):
    import matplotlib.pyplot as plt
    f, (ax_lc, ax_res) = fit.plot_bestfit()
    ax_lc.set_title(targ_name)
    # Exactly the grid EXOTIC used for high_res.
    times = np.linspace(np.min(fit.time), np.max(fit.time), len(high_res))
    phase, wraps_at = model_phases(times, fit.parameters["per"], fit.parameters["tmid"])
    ax_lc.plot(phase, np.insert(np.asarray(high_res, dtype=float), wraps_at, np.nan), "r", zorder=1000, lw=2)
    Path(save).mkdir(parents=True, exist_ok=True)
    try:
        f.savefig(Path(save) / f"FinalLightCurve_{targ_name}_{date}.png", bbox_inches="tight")
        f.savefig(Path(save) / f"FinalLightCurve_{targ_name}_{date}.pdf", bbox_inches="tight")
    except Exception:
        pass
    plt.close()


@contextmanager
def phase_correct_final_plot(namespace):
    original = namespace.get("plot_final_lightcurve")
    if callable(original):
        namespace["plot_final_lightcurve"] = wraps(original)(plot_final_lightcurve)
    try:
        yield
    finally:
        if callable(original):
            namespace["plot_final_lightcurve"] = original
