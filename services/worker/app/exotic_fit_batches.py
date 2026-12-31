"""prefill exact preliminary fits on spare interpreters"""
import ast
import copy
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
import warnings

import numpy as np

try:
    from .exotic_claret import accelerated_lm, with_globals
    from .exotic_fit_reuse import ReusedFits
    from .exotic_fit_validation import guarded_fitter
except ImportError:
    from exotic_claret import accelerated_lm, with_globals
    from exotic_fit_reuse import ReusedFits
    from exotic_fit_validation import guarded_fitter


_PRIOR = ("rprs", "ars", "per", "inc", "u0", "u1", "u2", "u3", "ecc", "omega", "tmid", "a1", "a2")
_FREE = ("rprs", "tmid", "inc", "a1", "a2")
_KINDS = (float, np.float64, int)
_HEADER = 2 + len(_PRIOR) + 2 * len(_FREE)
_MAX_BATCH = 128
_MAX_ROWS = 50_000
host_start = host_submit = host_close = None
share_owner = False


def add_prefetch(tree):
    if host_submit is None:
        return
    #only prefetch the pinned aperture loop
    loops = [loop for loop in ast.walk(tree) if isinstance(loop, ast.For)
             and ast.unparse(loop.iter) == "enumerate(annuli)" and ast.unparse(loop.target) == "(an, annulus)"
             and sum(isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "fit_lightcurve"
                     for call in ast.walk(loop)) == 2]
    if len(loops) == 1:
        instruction = ast.parse(
            "if _fit_batches is not None:\n"
            "    _fit_batches.prepare(a, an, times, jd_times, airmass, aper_data, "
            "len(exotic_infoDict['comp_stars']), ld, pDict, len(apers), len(annuli))"
        ).body[0]
        loops[0].body.insert(0, ast.increment_lineno(instruction, loops[0].lineno - 1))


def _pack(inputs):
    prior, bounds, times = inputs["prior"], inputs["bounds"], inputs["time"]
    if tuple(prior) != _PRIOR or tuple(bounds) != _FREE or not 5 < len(times) <= 8192:
        return None
    kinds = 0
    for index, value in enumerate(prior.values()):
        if type(value) not in _KINDS or type(value) is int and value != 0:
            return None
        kinds |= _KINDS.index(type(value)) << (index * 2)
    #preserve scalar types and all bits
    limits = np.asarray(list(bounds.values()), dtype=np.float64).ravel()
    header = [len(times), kinds, *prior.values(), *limits]
    return np.concatenate((header, times, inputs["data"], inputs["dataerr"], inputs["airmass"]))


def _solver():
    """load only numerical bodies from pinned sources"""
    from scipy.optimize import least_squares
    from pylightcurve.analysis.numerical_integration import gauss_numerical_integration

    root = Path(__file__).parent.parent
    path = root / "pylightcurve/models/exoplanet_lc.py"
    body = [node for node in ast.parse(path.read_text()).body if isinstance(node, ast.FunctionDef)
            or isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in ("integral_r", "integral_r_f")]
    model = dict(np=np, gauss_numerical_integration=gauss_numerical_integration)
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec"), model)
    path = root / "exotic/api/elca.py"
    tree = ast.parse(path.read_text())
    transit = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "transit")
    fitter = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "lc_fitter")
    fitter.body = [node for node in fitter.body if isinstance(node, ast.FunctionDef) and node.name == "fit_LM"]
    namespace = dict(copy=copy, np=np, least_squares=least_squares, pytransit=model["transit"])
    exec(compile(ast.Module(body=[transit, fitter], type_ignores=[]), str(path), "exec"), namespace)
    return accelerated_lm(namespace["lc_fitter"].fit_LM)


def worker_kernel():
    solve = _solver()

    def run(payload, count, errors):
        raw = np.frombuffer(payload, dtype=np.float64)
        if not (0 < count <= _MAX_BATCH and len(raw) <= 4 * _MAX_ROWS + _HEADER * count):
            raise ValueError("Invalid fit batch size")
        out = np.full((count, 10), np.nan, dtype=np.float64)
        cursor = 0
        stream = io.StringIO()
        with (redirect_stdout(stream), redirect_stderr(stream), np.errstate(**errors),
              warnings.catch_warnings(record=True) as emitted):
            warnings.simplefilter("always")
            for row in out:
                size, kinds = map(int, raw[cursor:cursor + 2])
                if not 5 < size <= 8192:
                    raise ValueError("Invalid fit series length")
                values = raw[cursor + 2:cursor + 2 + len(_PRIOR)]
                prior = {name: _KINDS[(kinds >> (2 * k)) & 3](value)
                         for k, (name, value) in enumerate(zip(_PRIOR, values, strict=True))}
                cursor += _HEADER
                bounds = dict(zip(_FREE, raw[cursor - 10:cursor].reshape(5, 2), strict=True))
                time, data, error, airmass = raw[cursor:cursor + 4 * size].reshape(4, size)
                cursor += 4 * size
                candidate = SimpleNamespace(time=time, data=data, dataerr=error, airmass=airmass,
                                            bounds=bounds, prior=prior, create_fit_variables=lambda: None)
                before = len(emitted), stream.tell()
                try:
                    solve(candidate)
                    result = [state[key] for state in (candidate.parameters, candidate.prior) for key in _FREE]
                    if before == (len(emitted), stream.tell()) and all(type(v) is np.float64 for v in result):
                        row[:] = result
                except Exception:
                    continue  #owner retries noisy or failed candidates
        if cursor != len(raw):
            raise ValueError("Incorrect fit batch length")
        return out

    return run


def _packet(rows):
    offsets = np.cumsum([0, *(len(row) for row in rows)], dtype=np.int32)
    return np.concatenate(rows), offsets


def _response(data, count):
    if data is None:
        raise ValueError("Fit worker unavailable")
    payload = data.to_py() if hasattr(data, "to_py") else data
    return np.frombuffer(payload, dtype=np.float64).reshape(count, 10)


class _Collected(Exception):
    pass


class CandidateBatches:
    def __init__(self, candidate, reuse, submit, release, share):
        self.reuse, self.submit, self.release, self.share = reuse, submit, release, share
        self.started, self.next, self.solve = None, 0, None
        self.requests = {}
        self.preview = with_globals(candidate, lc_fitter=guarded_fitter(self._collect), log_info=lambda *a, **kw: None)

    def _collect(self, time, data, dataerr, airmass, prior, bounds, **kwargs):
        key = self.reuse.key(time, data, dataerr, airmass, prior, bounds, **kwargs)
        if key is not None and key not in self.requests and key not in self.reuse.cache:
            inputs = dict(time=time, data=data, dataerr=dataerr, airmass=airmass, prior=prior,
                          bounds=bounds, jd_times=kwargs["jd_times"])
            row = _pack(inputs)
            if row is not None:
                self.requests[key] = inputs, row
        raise _Collected

    def _preview(self, a, first, stop, times, jd, airmass, aperture, stars, ld, params):
        #restore random state before actual ranking
        state = np.random.get_state()
        try:
            with warnings.catch_warnings(record=True):
                for an in range(first, stop):
                    target = aperture["target"][:, a, an]
                    for star in range(stars + 1):
                        if star == 0:
                            args = times, target, np.ones(len(times)), airmass, ld, params, jd
                        else:
                            comp = aperture[f"comp{star}"][:, a, an]
                            mask = np.isfinite(comp)
                            args = times[mask], target[mask], comp[mask], airmass[mask], ld, params, jd[mask]
                        if len(args[0]) < 2 or not np.isfinite(args[0]).all():
                            continue
                        try:
                            self.preview(*args)
                        except (_Collected, ValueError, ZeroDivisionError, FloatingPointError, OverflowError):
                            continue
        finally:
            np.random.set_state(state)

    def _run(self, rows):
        errors = np.geterr()
        if not self.share:
            return _response(self.submit(*_packet(rows), json.dumps(errors)), len(rows))
        from pyodide.ffi import can_run_sync, run_sync
        if not can_run_sync():
            raise RuntimeError("Cannot suspend this interpreter")
        if self.solve is None:
            if host_start is not None and not run_sync(host_start()):
                raise RuntimeError("No spare interpreter available")
            self.solve = worker_kernel()
        #two helpers alongside the owning interpreter
        indices = np.arange(len(rows))
        local = indices[::3]
        remote = np.concatenate((indices[2::3], indices[1::3]))
        pending = self.submit(*_packet([rows[i] for i in remote]), json.dumps(errors))
        if pending is None:
            raise RuntimeError("No spare interpreter available")
        result = np.empty((len(rows), 10), dtype=np.float64)
        result[local] = self.solve(np.concatenate(rows[::3]), len(local), errors)
        result[remote] = _response(run_sync(pending), len(remote))
        return result

    def _restore(self, key, inputs, solution):
        if not np.isfinite(solution).all():
            return
        bounds = np.asarray(list(inputs["bounds"].values()))
        values = solution.reshape(2, 5)
        if np.any(values < bounds[:, 0]) or np.any(values > bounds[:, 1]):
            return
        trial = self.reuse.original

        def solved(*args, **kwargs):
            inputs["prior"].update(zip(_FREE, solution[5:], strict=True))
            return SimpleNamespace(x=solution[:5])

        #populate every field through exotic itself
        fit = with_globals(trial.__mro__[1].fit_LM, least_squares=solved)
        result = trial.__new__(trial)
        result.fit_LM = lambda: fit(result)
        with warnings.catch_warnings(record=True) as emitted:
            warnings.simplefilter("always")
            trial.__init__(result, mode="lm", **inputs)
        del result.fit_LM
        if not emitted:
            self.reuse.save(key, result, inputs)

    def prepare(self, a, an, times, jd, airmass, aperture, stars, ld, params, radii, widths):
        index = a * widths + an
        if self.submit is None or index < self.next:
            return
        if self.started is None:
            self.started = perf_counter()
            return
        if self.next == 0:
            #skip startup for short searches
            if (perf_counter() - self.started) * radii * widths < 45:
                self.close()
                return
        width = min(_MAX_BATCH // (stars + 1), _MAX_ROWS // ((stars + 1) * max(len(times), 1)), widths - an)
        if width <= 0 or not 1 <= stars <= 12:
            self.close()
            return
        self.next = index + width
        try:
            self._preview(a, an, an + width, times, jd, airmass, aperture, stars, ld, params)
            if len(self.requests) >= 6:
                results = self._run([row for _, row in self.requests.values()])
                for (key, (inputs, _)), solution in zip(self.requests.items(), results, strict=True):
                    self._restore(key, inputs, solution)
        except Exception:
            self.close()  #serial path remains authoritative
        finally:
            self.requests.clear()
            if self.next >= radii * widths:
                self.close()

    def close(self):
        self.submit = self.solve = self.preview = self.reuse = None
        self.requests.clear()
        if self.release is not None:
            try:
                self.release()
            except Exception:
                pass  #optional worker cleanup only
            self.release = None


def schedule(candidate):
    if host_submit is not None:
        fitter = getattr(candidate, "__globals__", {}).get("lc_fitter")
        reuse = getattr(fitter, "__wrapped__", None)
        if isinstance(reuse, ReusedFits):
            return CandidateBatches(candidate, reuse, host_submit, host_close, share_owner)
    return None
