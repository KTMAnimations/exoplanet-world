"""final light curve and optional diagnostics"""
from contextlib import contextmanager
from copy import copy
from functools import wraps
from pathlib import Path
import sys
from types import FunctionType, SimpleNamespace


def final_lightcurve(fit, high_res, targ_name, save, date):
    """plot one model in observation order"""
    import matplotlib.pyplot as plt
    import numpy as np

    view = copy(fit)
    if np.any(np.diff(fit.phase_upsample) < 0):
        #keep both panels on one timeline
        period, mid = fit.parameters["per"], fit.parameters["tmid"]
        phases = (fit.time_upsample - mid) / period
        cycle = np.rint((phases[0] + phases[-1]) / 2)
        view.phase = (fit.time - mid) / period - cycle
        view.phase_upsample = phases - cycle

    #exotic already draws the sampled model
    figure, _ = view.plot_bestfit(title=targ_name)
    try:
        directory = Path(save)
        directory.mkdir(parents=True, exist_ok=True)
        for extension in ("png", "pdf"):
            figure.savefig(directory / f"FinalLightCurve_{targ_name}_{date}.{extension}", bbox_inches="tight")
    finally:
        plt.close(figure)


class _StaticTicks:
    #reuse geometry across layout passes
    def __init__(self, axis):
        self.panel = axis.axes
        self.compute = axis._update_ticks
        self.boxes = axis._get_tick_bboxes
        self.geometry = self.ticks = self.renderer = self.extents = None

    def update(self):
        panel = self.panel
        geometry = panel.bbox.get_points().tobytes(), panel.viewLim.get_points().tobytes(), panel.figure.dpi
        if geometry != self.geometry:
            self.ticks = self.compute()
            self.geometry = geometry
            self.renderer = self.extents = None
        return self.ticks

    def labels(self, ticks, renderer):
        if ticks is not self.ticks:
            return self.boxes(ticks, renderer)
        if self.extents is None or renderer is not self.renderer:
            self.extents = self.boxes(ticks, renderer)
            self.renderer = renderer
        return self.extents


def _static_statistics(original, plt, *args, **kwargs):
    import matplotlib
    if (matplotlib.__version__ != "3.5.2" or matplotlib.get_backend().lower() != "agg"
            or not isinstance(original, FunctionType) or original.__module__ not in ("plots", "exotic.plots")
            or not original.__code__.co_filename.endswith("/exotic/plots.py")
            or original.__name__ != "plot_obs_stats" or original.__globals__.get("plt") is not plt):
        return original(*args, **kwargs)
    from exotic.version import __version__
    if __version__ != "4.3.1":
        return original(*args, **kwargs)
    from matplotlib.ticker import AutoLocator, NullFormatter, NullLocator, ScalarFormatter
    patched = []

    def restore():
        while patched:
            axis = patched.pop()
            del axis._update_ticks, axis._get_tick_bboxes

    def layout():
        #only unmodified linear statistics panels
        panels = plt.gcf().get_axes()
        if len(panels) == 6 and all(len(panel.lines) == 1 for panel in panels):
            for panel in panels:
                for axis in (panel.xaxis, panel.yaxis):
                    if (axis.get_scale() == "linear" and type(axis.get_major_locator()) is AutoLocator
                            and type(axis.get_major_formatter()) is ScalarFormatter
                            and type(axis.get_minor_locator()) is NullLocator
                            and type(axis.get_minor_formatter()) is NullFormatter
                            and "_update_ticks" not in vars(axis) and "_get_tick_bboxes" not in vars(axis)):
                        cache = _StaticTicks(axis)
                        axis._update_ticks, axis._get_tick_bboxes = cache.update, cache.labels
                        patched.append(axis)
        return plt.tight_layout()

    def close():
        restore()
        return plt.close()

    facade = SimpleNamespace(subplots=plt.subplots, tight_layout=layout, close=close)
    draw = FunctionType(original.__code__, dict(original.__globals__, plt=facade),
                        original.__name__, original.__defaults__, original.__closure__)
    try:
        return draw(*args, **kwargs)
    finally:
        restore()


@contextmanager
def optional_diagnostics(namespace):
    originals = {}
    for name in ("plot_fov", "plot_centroids", "plot_flux", "plot_obs_stats"):
        original = namespace.get(name)
        if not callable(original):
            continue
        originals[name] = original

        def renderer(original, name):
            @wraps(original)
            def render(*args, **kwargs):
                import matplotlib.pyplot as plt
                previous = set(plt.get_fignums())
                try:
                    if name == "plot_obs_stats" and sys.platform == "emscripten":
                        return _static_statistics(original, plt, *args, **kwargs)
                    return original(*args, **kwargs)
                except (ValueError, IndexError, TypeError, RuntimeError) as error:
                    namespace["log"].warning("Optional %s diagnostic unavailable: %s", name, error)
                    return None
                finally:
                    for figure in set(plt.get_fignums()) - previous:
                        plt.close(figure)
            return render

        namespace[name] = renderer(original, name)
    try:
        yield
    finally:
        namespace.update(originals)
