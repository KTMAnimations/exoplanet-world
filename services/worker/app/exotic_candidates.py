"""speed up preliminary aperture search only"""
import ast
import copy
import sys
from types import CodeType, FunctionType

import numpy as np

try:
    from .exotic_claret import accelerated_lm
except ImportError:
    from exotic_claret import accelerated_lm


def _quiet_arithmetic():
    """exclude platforms that signal invalid reductions"""
    if sys.platform != "emscripten" or np.__version__ != "1.26.4":
        return False
    try:
        rows = np.array([[np.inf, -np.inf, 0.], [np.inf, np.nan, 1.]])
        with np.errstate(all="raise"):
            return bool(np.isnan(np.nanstd(rows, axis=1)).all())
    except (FloatingPointError, ValueError):
        return False


def _bootstrap_widths(res):
    if np.isfinite(res).all():
        return np.nanstd(np.random.choice(res, (100, 25)), axis=1)
    if any(mode not in ("warn", "ignore") for mode in np.geterr().values()):
        return None
    state = np.random.get_state()
    try:
        samples = np.random.choice(res, (100, 25))
        #empty rows warn individually in numpy
        if not np.isnan(samples).all(axis=1).any():
            return np.nanstd(samples, axis=1)
    except (ValueError, MemoryError, FloatingPointError):
        pass
    np.random.set_state(state)
    return None


def candidate_clip(tree, original):
    """batch 100 bootstrap samples of 25"""
    if not isinstance(original, FunctionType):
        return original
    function = next((n for n in tree.body if isinstance(n, ast.FunctionDef)
                     and n.name == "sigma_clip" and n.lineno == original.__code__.co_firstlineno), None)
    if function is None:
        return original
    expected = ast.parse("np.nanmedian([np.nanstd(np.random.choice(res, 25)) for i in range(100)])", mode="eval").body
    matches = [n for n in ast.walk(function) if isinstance(n, ast.Assign) and ast.dump(n.value) == ast.dump(expected)]
    if len(matches) != 1:
        return original
    assignment = matches[0]
    namespace = original.__globals__
    width = "np.nanstd(np.random.choice(res, (100, 25)), axis=1)"
    condition = "np.isfinite(res).all()"
    if namespace.get("np") is np and _quiet_arithmetic():
        namespace = dict(namespace, _bootstrap_widths=_bootstrap_widths)
        width = "_widths"
        condition = "(_widths := _bootstrap_widths(res)) is not None"
    fast = ast.parse(
        f"np.nanmedian({width}) if type(res) is np.ndarray and res.ndim == 1 "
        f"and res.dtype == np.float64 and {condition} else None", mode="eval").body
    fast = ast.increment_lineno(fast, assignment.lineno - 1)
    fast.orelse = assignment.value
    assignment.value = fast
    compiled = compile(ast.Module(body=[function], type_ignores=[]), original.__code__.co_filename, "exec")
    code = next(item for item in compiled.co_consts if isinstance(item, CodeType) and item.co_name == original.__name__)
    return FunctionType(code, namespace, original.__name__, original.__defaults__)


def candidate_fitter(fitter):
    """compute ranking quantities, fill diagnostics later"""
    if not isinstance(fitter, type) or (fitter.__module__, fitter.__name__) != ("exotic.api.elca", "lc_fitter"):
        return fitter
    elca = fitter.create_fit_variables.__globals__

    class Trial(fitter):
        fit_LM = accelerated_lm(fitter.fit_LM)

        def create_fit_variables(self):
            if self.mode != "lm" or np.ndim(self.airmass) != 1:
                return super().create_fit_variables()
            self.transit = elca["transit"](self.time, self.parameters)
            self.airmass_model = self.parameters['a1'] * np.exp(self.parameters.get('a2', 0) * self.airmass)
            self.model = self.transit * self.airmass_model
            self.residuals = self.data - self.model

        def __deepcopy__(self, memo):
            #deep copy needs fully populated object
            retained = fitter.__new__(fitter)
            memo[id(self)] = retained
            retained.__dict__.update(copy.deepcopy(vars(self), memo))
            if self.mode == "lm" and np.ndim(self.airmass) == 1:
                retained.create_fit_variables()
            return retained

    return Trial
