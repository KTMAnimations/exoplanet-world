"""Retain exact row identities through the pinned fitter's own masks."""
import ast
from pathlib import Path
from types import CodeType, FunctionType
from functools import wraps

import numpy as np

try:
    from .exotic_candidates import candidate_clip, candidate_fitter
    from .exotic_fit_reuse import ReusedFits
    from .exotic_fit_validation import guarded_fitter
except ImportError:
    from exotic_candidates import candidate_clip, candidate_fitter
    from exotic_fit_reuse import ReusedFits
    from exotic_fit_validation import guarded_fitter


def capture_fit_rows(original, *, optimize=False):
    source = Path(original.__code__.co_filename)
    tree = ast.parse(source.read_text())
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == original.__name__ and node.lineno == original.__code__.co_firstlineno)
    expected = ast.parse("return myfit, f1, f2").body[0]
    returns = 0

    class Capture(ast.NodeTransformer):
        def visit_Return(self, node):
            nonlocal returns
            if ast.dump(node) != ast.dump(expected):
                return node
            returns += 1
            replacement = ast.parse(
                "myfit._source_rows = si[~filtered_data][~nanmask]\n"
                "return myfit, f1[~nanmask], f2[~nanmask]"
            ).body
            for item in replacement:
                ast.increment_lineno(item, node.lineno - 1)
            return replacement

    function = Capture().visit(function)
    if returns != 1:
        raise RuntimeError("The row adapter does not match pinned EXOTIC 4.3.1.")
    compiled = compile(ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[])), str(source), "exec")
    code = next(item for item in compiled.co_consts if isinstance(item, CodeType) and item.co_name == original.__name__)
    namespace = original.__globals__
    if optimize:
        fitter = namespace["lc_fitter"]
        trial = candidate_fitter(fitter)
        # Validation stays outside the reuse, so it checks every trial's inputs
        # and result. Any fitter other than the pinned search class is untouched.
        namespace = dict(namespace, sigma_clip=candidate_clip(tree, namespace["sigma_clip"]),
                         lc_fitter=guarded_fitter(trial if trial is fitter else ReusedFits(trial)))
    return wraps(original)(FunctionType(code, namespace, original.__name__, original.__defaults__))


def align_selected_fit(fit, centroids, fluxes):
    rows = np.asarray(fit._source_rows)
    if rows.ndim != 1 or rows.dtype.kind not in "iu" or len(rows) != len(fit.time):
        raise ValueError("The selected fit has invalid source-frame indices.")
    aligned = {}
    for name, value in centroids.items():
        values = np.asarray(value)
        if values.ndim != 1 or np.any(rows < 0) or np.any(rows >= len(values)):
            raise ValueError("The selected fit cannot be matched to its original frame centroids.")
        aligned[name] = values[rows]
    if any(np.asarray(values).shape != rows.shape for values in fluxes.values()):
        raise ValueError("The selected fit's fluxes do not match its retained frames.")
    centroids.update(aligned)
