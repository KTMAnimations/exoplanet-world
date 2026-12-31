"""skip undefined candidate cadences"""
import ast
from collections import Counter
from contextlib import contextmanager
from functools import wraps
import json
import os
from pathlib import Path
from types import CodeType, FunctionType

import numpy as np

try:
    from . import exotic_fit_batches
    from .exotic_alignment import registration_pair, registration_reference
    from .exotic_aperture_cache import add_frame_grid, measure_frame
    from .exotic_fit_rows import align_selected_fit, capture_fit_rows
    from .exotic_fit_validation import FitSetupError, guarded_fitter, validate_series
    from .exotic_fit_progress import reporting_candidates
    from .exotic_startup import registration_frames
    from .soi_registration import register
except ImportError:
    import exotic_fit_batches
    from exotic_alignment import registration_pair, registration_reference
    from exotic_aperture_cache import add_frame_grid, measure_frame
    from exotic_fit_rows import align_selected_fit, capture_fit_rows
    from exotic_fit_validation import FitSetupError, guarded_fitter, validate_series
    from exotic_fit_progress import reporting_candidates
    from exotic_startup import registration_frames
    from soi_registration import register


NO_USABLE_FIT = (
    "No usable light-curve fit remained after testing the selected stars and apertures. "
    "Review the target, comparison stars, frame exclusions, and observation timestamps."
)


def _orbit_nonconvergence(error):
    if type(error) is not RuntimeError or error.args != ("Failed to find a solution in 10000 loops",):
        return False
    trace = error.__traceback__
    while trace.tb_next:
        trace = trace.tb_next
    frame = trace.tb_frame
    return (frame.f_code.co_name == "planet_orbit"
            and frame.f_globals.get("__name__") == "pylightcurve.models.exoplanet_lc")


def guarded_lightcurve(original, skipped):
    @wraps(original)
    def fit(times, *args, _source_indices=None, **kwargs):
        samples = np.asarray(times)
        #reject whole candidate, never invent times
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
        try:
            result = original(times, *args, **kwargs)
        except FitSetupError:
            raise
        except (ValueError, FloatingPointError, OverflowError, ZeroDivisionError, np.linalg.LinAlgError, RuntimeError) as error:
            if getattr(original, "_validated_candidate", False) is not True:
                raise
            if isinstance(error, RuntimeError) and not _orbit_nonconvergence(error):
                raise
            skipped[f"numerical fit rejected: {type(error).__name__}: {str(error)[:240]}"] += 1
            return None, None, None
        if result[0] is not None and hasattr(result[0], "_source_rows"):
            base = np.arange(len(samples)) if _source_indices is None else np.asarray(_source_indices)
            result[0]._source_rows = base[result[0]._source_rows]
        return result
    return fit


def guard_selection(tree):
    """correct three none checks before scoring"""
    ranking = ast.parse("photometry_info['min_std'] > res_std and myfit is not None", mode="eval").body
    selection = ast.parse("photometry_info['min_aperture'] == 0", mode="eval").body

    class Guard(ast.NodeTransformer):
        ranks = 0
        final = 0
        subsets = 0
        columns = 0

        def visit_Call(self, node):
            self.generic_visit(node)
            if isinstance(node.func, ast.Name) and node.func.id == "fit_lightcurve" and isinstance(node.args[0], ast.Subscript):
                if ast.unparse(node.args[0]) != "times[aper_mask]":
                    raise RuntimeError("Unrecognized pinned EXOTIC fitting subset.")
                node.keywords.append(ast.keyword(arg="_source_indices", value=ast.parse("np.flatnonzero(aper_mask)", mode="eval").body))
                self.subsets += 1
            return node

        def visit_Assign(self, node):
            self.generic_visit(node)
            #slice measured series before masking
            if (len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id == "cFlux" and ast.unparse(node.value) == "aper_data[ckey][aper_mask][:, a, an]"):
                node.value = ast.increment_lineno(ast.parse("aper_data[ckey][:, a, an][aper_mask]", mode="eval").body, node.lineno - 1)
                self.columns += 1
            if (any(isinstance(target, ast.Name) and target.id == "goodAirmasses" for target in node.targets)
                    and ast.unparse(node.value) == "best_fit_lc.airmass"):
                check = ast.parse("_validate_final_series(goodTimes, goodFluxes, goodNormUnc, goodAirmasses)").body[0]
                ast.increment_lineno(check, node.lineno-1)
                return [node, check]
            return node

        def visit_If(self, node):
            self.generic_visit(node)
            if ast.dump(node.test) == ast.dump(ranking):
                node.test.values.reverse()
                align = ast.parse("_align_selected_fit(myfit, centroid_positions, flux_values)").body[0]
                ast.increment_lineno(align, node.lineno-1)
                node.body.append(align)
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
    if (guard.ranks, guard.final, guard.subsets, guard.columns) != (3, 1, 1, 1):
        raise RuntimeError("The light-curve candidate guard does not match pinned EXOTIC 4.3.1.")
    return ast.fix_missing_locations(result)


def guard_reference_comparisons(main):
    """keep wcs fallback, handle missing fits"""
    loops = [node for node in ast.walk(main) if isinstance(node, ast.For)
             and ast.unparse(node.iter) == "enumerate(exotic_infoDict['comp_stars'])"
             and ast.unparse(node.target) == "(j, coord)"
             and isinstance(node.body[-1], ast.If)
             and ast.unparse(node.body[-1].test) == "i == 0"
             and "tar_comp_dist[ckey]" in ast.unparse(node.body[-1])]
    if len(loops) != 1:
        raise RuntimeError("The reference comparison guard does not match pinned EXOTIC 4.3.1.")
    loop = loops[0]
    #skip comparisons outside the rotated detectors
    unavailable = ast.parse("""
if j in getattr(tform, "_soi_unavailable", ()):
    psf_data[ckey][i] = np.nan
    continue
""").body[0]
    loop.body.insert(-2, ast.increment_lineno(unavailable, loop.lineno - 1))
    #missing reference distance stays missing
    missing = ast.parse("""
if not np.isfinite(psf_data[ckey][0, :2]).all():
    tar_comp_dist[ckey][:] = np.nan
    continue
""").body[0]
    loop.body[-1].body.insert(0, ast.increment_lineno(missing, loop.lineno - 1))
    check = ast.parse("""
if i == 0 and not any(np.isfinite(distance).all() for distance in tar_comp_dist.values()):
    raise ValueError("No comparison star could be measured in the starting frame after alignment. Choose other comparisons or exclude that frame.")
""").body[0]
    handler = next(node for node in ast.walk(main) if isinstance(node, ast.ExceptHandler) and loop in node.body)
    handler.body.insert(handler.body.index(loop) + 1, ast.increment_lineno(check, loop.lineno - 1))


def guarded_entry(entry):
    if "fit_lightcurve" not in entry.__code__.co_names:
        return entry
    source = Path(entry.__code__.co_filename)
    tree = ast.parse(source.read_text())
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                and node.name == entry.__name__ and node.lineno == entry.__code__.co_firstlineno)
    guard_reference_comparisons(main)
    registration = [node for node in ast.walk(main) if isinstance(node, ast.For)
                    and ast.unparse(node.iter) == "enumerate(inputfiles)"
                    and ast.unparse(node.target) == "(i, fileName)"
                    and ast.unparse(node.body[-1]) == "del imageData"]
    if len(registration) != 1:
        raise RuntimeError("The registration loop does not match pinned EXOTIC 4.3.1.")
    registration[0].iter.func.id = "_registration_frames"
    add_frame_grid(registration[0])
    reference = [node for node in ast.walk(registration[0]) if isinstance(node, ast.Assign)
                 and ast.unparse(node) == "firstImage = np.copy(imageData)"]
    transform = [node for node in ast.walk(registration[0]) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "transformation"
                 and ast.unparse(node) == "transformation(np.array([imageData, firstImage]), fileName)"]
    if len(reference) == len(transform) == 1:
        reference[0].value.func = ast.Name(id="_registration_reference", ctx=ast.Load())
        transform[0].args[0].func = ast.Name(id="_registration_pair", ctx=ast.Load())
        #keep both detector headers for registration
        reference[0].targets = [ast.Tuple([reference[0].targets[0], ast.Name("_first_header", ast.Store())], ast.Store())]
        reference[0].value = ast.Tuple([reference[0].value, ast.Name("image_header", ast.Load())], ast.Load())
        call = transform[0]
        call.args = [call.func, *call.args, *(ast.Name(name, ast.Load()) for name in
                     ("_first_header", "image_header", "exotic_UIprevTPX", "exotic_UIprevTPY")),
                     ast.Subscript(ast.Name("exotic_infoDict", ast.Load()), ast.Constant("comp_stars"), ast.Load())]
        call.func = ast.Name("_register_mosaic", ast.Load())
    guarded = guard_selection(ast.Module(body=[main], type_ignores=[]))
    exotic_fit_batches.add_prefetch(guarded)
    if sum(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_validate_final_series"
           for node in ast.walk(guarded)) != 1:
        raise RuntimeError("The final-fit guard does not match pinned EXOTIC 4.3.1.")
    compiled = compile(guarded, str(source), "exec")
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
    fitter = namespace.get("lc_fitter")
    candidate = capture_fit_rows(original, optimize=True) if isinstance(original, FunctionType) and "sigma_clip" in original.__code__.co_names else original
    if candidate is not original:
        candidate._validated_candidate = True
    batches = exotic_fit_batches.schedule(candidate)
    namespace["fit_lightcurve"] = reporting_candidates(guarded_lightcurve(candidate, skipped))
    helpers = {"_fit_batches": batches, "_align_selected_fit": align_selected_fit, "_validate_final_series": validate_series,
               "_registration_frames": registration_frames, "_registration_reference": registration_reference,
               "_registration_pair": registration_pair, "_register_mosaic": register,
               "_measure_apertures": measure_frame}
    previous = {key: namespace.get(key) for key in helpers}
    namespace.update(helpers)
    if callable(fitter):
        namespace["lc_fitter"] = guarded_fitter(fitter)
    try:
        yield
    finally:
        if batches is not None:
            batches.close()
        namespace["fit_lightcurve"] = original
        if callable(fitter):
            namespace["lc_fitter"] = fitter
        for key, value in previous.items():
            if value is None:
                namespace.pop(key, None)
            else:
                namespace[key] = value
        if skipped:
            namespace["log"].warning("Skipped unusable light-curve candidates: " + "; ".join(
                f"{count} with {reason}" for reason, count in sorted(skipped.items())))
        if root := os.environ.get("EXOPLANET_WORLD_JOB_ROOT"):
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
