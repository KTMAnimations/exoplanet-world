"""Skip undefined candidate cadences without changing EXOTIC's valid fits."""
import ast
from collections import Counter
from contextlib import contextmanager
from functools import wraps
import json
import os
from pathlib import Path
from types import CodeType, FunctionType

import numpy as np


NO_USABLE_FIT = (
    "No usable light-curve fit remained after testing the selected stars and apertures. "
    "Review the target, comparison stars, frame exclusions, and observation timestamps."
)


def guarded_lightcurve(original, skipped):
    @wraps(original)
    def fit(times, *args, **kwargs):
        samples = np.asarray(times)
        # EXOTIC normally returns (None, None, None) for unusable photometry,
        # but computes int(... / cadence) before checking for empty input.
        # Reject the entire candidate; never invent times or fill missing flux.
        reason = None
        if samples.ndim != 1:
            raise ValueError("Light-curve timestamps must be a one-dimensional array.")
        if samples.size < 2:
            reason = "fewer than two timestamps"
        elif not np.isfinite(samples).all():
            reason = "nonfinite timestamps"
        else:
            cadence = np.mean(np.diff(np.sort(samples)))
            if not np.isfinite(cadence) or cadence <= 0:
                reason = "no positive finite cadence"
        if reason:
            skipped[reason] += 1
            return None, None, None
        return original(times, *args, **kwargs)
    return fit


def guard_selection(tree):
    """Correct the three pinned None checks before reading a candidate's score."""
    ranking = ast.parse("photometry_info['min_std'] > res_std and myfit is not None", mode="eval").body
    selection = ast.parse("photometry_info['min_aperture'] == 0", mode="eval").body

    class Guard(ast.NodeTransformer):
        ranks = 0
        final = 0

        def visit_If(self, node):
            self.generic_visit(node)
            if ast.dump(node.test) == ast.dump(ranking):
                node.test.values.reverse()
                self.ranks += 1
            if not self.final and ast.dump(node.test) == ast.dump(selection):
                self.final += 1
                check = ast.parse(
                    "if photometry_info['best_fit_lc'] is None:\n"
                    f"    raise ValueError({NO_USABLE_FIT!r})"
                ).body[0]
                ast.increment_lineno(check, node.lineno - 1)
                return [check, node]
            return node

    guard = Guard()
    result = guard.visit(tree)
    if (guard.ranks, guard.final) != (3, 1):
        raise RuntimeError("The light-curve candidate guard does not match pinned EXOTIC 4.3.1.")
    return ast.fix_missing_locations(result)


def guarded_entry(entry):
    if "fit_lightcurve" not in entry.__code__.co_names:
        return entry
    source = Path(entry.__code__.co_filename)
    tree = ast.parse(source.read_text())
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                and node.name == entry.__name__ and node.lineno == entry.__code__.co_firstlineno)
    compiled = compile(guard_selection(ast.Module(body=[main], type_ignores=[])), str(source), "exec")
    code = next(value for value in compiled.co_consts if isinstance(value, CodeType) and value.co_name == entry.__name__)
    result = FunctionType(code, entry.__globals__, entry.__name__, entry.__defaults__, entry.__closure__)
    result.__kwdefaults__ = entry.__kwdefaults__
    return wraps(entry)(result)


@contextmanager
def guarded_fitting(namespace):
    original = namespace.get("fit_lightcurve")
    if not callable(original):
        yield
        return
    skipped = Counter()
    namespace["fit_lightcurve"] = guarded_lightcurve(original, skipped)
    try:
        yield
    finally:
        namespace["fit_lightcurve"] = original
        if skipped:
            namespace["log"].warning("Skipped unusable light-curve candidates: " + "; ".join(
                f"{count} with {reason}" for reason, count in sorted(skipped.items())))
        if root := os.environ.get("EXORELAY_JOB_ROOT"):
            temporary = Path(root) / "fit-trials.json.tmp"
            try:
                temporary.write_text(json.dumps({"version": 1, "skipped_candidates": dict(skipped),
                    "policy": "skip undefined candidate cadence; retain native EXOTIC fits and ranking"}))
                temporary.replace(Path(root) / "fit-trials.json")
            except OSError:
                namespace["log"].warning("Could not save the light-curve candidate audit summary.")
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
