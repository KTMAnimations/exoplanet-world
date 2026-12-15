"""Accelerate only EXOTIC 4.3.1's preliminary aperture search."""
import ast
import copy
from types import CodeType, FunctionType

import numpy as np

try:
    from .exotic_claret import accelerated_lm
except ImportError:
    from exotic_claret import accelerated_lm


def candidate_clip(tree, original):
    """Batch the original 100 independent 25-element bootstrap samples.

    The legacy NumPy RNG draws the same flat sequence with replacement.
    Restrict this substitution to the exact pinned expression and plain
    finite doubles. The final clipping pass still uses the CLI's function.
    """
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
    fast = ast.parse(
        "np.nanmedian(np.nanstd(np.random.choice(res, (100, 25)), axis=1)) "
        "if type(res) is np.ndarray and res.ndim == 1 and res.dtype == np.float64 and np.isfinite(res).all() "
        "else None", mode="eval").body
    fast = ast.increment_lineno(fast, assignment.lineno - 1)
    fast.orelse = assignment.value
    assignment.value = fast
    compiled = compile(ast.Module(body=[function], type_ignores=[]), original.__code__.co_filename, "exec")
    code = next(item for item in compiled.co_consts if isinstance(item, CodeType) and item.co_name == original.__name__)
    return FunctionType(code, original.__globals__, original.__name__, original.__defaults__)


def candidate_fitter(fitter):
    """Compute only the native quantities used in ranking, then fill in diagnostics on retention."""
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
            # The CLI takes a deep copy for each new leader and each retained
            # reference star. Return a fully populated native object in both cases.
            retained = fitter.__new__(fitter)
            memo[id(self)] = retained
            retained.__dict__.update(copy.deepcopy(vars(self), memo))
            if self.mode == "lm" and np.ndim(self.airmass) == 1:
                retained.create_fit_variables()
            return retained

    return Trial
