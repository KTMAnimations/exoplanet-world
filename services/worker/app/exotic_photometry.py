"""Evaluate independent pinned aperture trials in two processes, sharing pixels."""
import ast
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from functools import wraps
import importlib.util
import multiprocessing
import os
from pathlib import Path
import sys
import weakref

import numpy as np

try:
    from .exotic_aperture_cache import cached_aperture_kernel
except ImportError:  # The reduction launcher also loads this module as a script.
    from exotic_aperture_cache import cached_aperture_kernel


_worker_pixels = None
_worker_kernel = None
_worker_events = None


class _Events:
    def __init__(self):
        self.items = []

    def skyBackgroundWarning(self, *args):
        self.items.append(("skyBackgroundWarning", args))

    def debug(self, message):
        self.items.append(("debug", (message,)))


def _initialize(raw, shape):
    global _worker_pixels, _worker_kernel, _worker_events
    from photutils.aperture import CircularAperture
    from scipy.stats import mode

    _worker_pixels = np.frombuffer(raw, dtype=np.float64).reshape(shape)
    _worker_pixels.flags.writeable = False
    _worker_events = _Events()
    # Load only these original bodies. Importing the CLI would initialize remote
    # databases and a competing file logger in each child process.
    source = Path(importlib.util.find_spec("exotic.exotic").origin)
    names = {"mesh_box", "aperPhot", "skybg_phot"}
    body = [node for node in ast.parse(source.read_text()).body
            if isinstance(node, ast.FunctionDef) and node.name in names]
    if {node.name for node in body} != names:
        raise RuntimeError("The pinned EXOTIC photometry helpers are unavailable")
    namespace = {"np": np, "CircularAperture": CircularAperture, "mode": mode,
                 "plateStatus": _worker_events, "log": _worker_events}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(source), "exec"), namespace)
    # Reuse only exact aperture geometry; keep the original pixel/background
    # arithmetic and extract fresh pixels for every annulus trial.
    _worker_kernel = cached_aperture_kernel(namespace["aperPhot"])


def _measure(task):
    index, xc, yc, pairs, errors = task
    np.seterr(**errors)
    _worker_events.items.clear()
    values = [_worker_kernel(_worker_pixels, index, xc, yc, r, dr) for r, dr in pairs]
    return index, values, list(_worker_events.items)


class ParallelPhotometry:
    def __init__(self, original, caller_code, status, log, *, workers=None):
        self.original, self.caller_code = original, caller_code
        self.status, self.log = status, log
        self.workers = min(2, os.cpu_count() or 1) if workers is None else max(1, min(2, workers))
        self.pool = self.raw = self.shared = None
        self.data_ref = None
        self.positions, self.results = {}, {}
        self.sigma = None
        self.pairs = None
        self.disabled = self.workers < 2

    def track_centroid(self, original):
        @wraps(original)
        def fitted(data, pos, starIndex, *args, **kwargs):
            result = original(data, pos, starIndex, *args, **kwargs)
            if not self.disabled:
                self.record(data, starIndex, result)
            return result
        return fitted

    def record(self, data, index, parameters):
        if self.data_ref is None or self.data_ref() is not data:
            self.data_ref = weakref.ref(data)
            self.positions, self.results = {}, {}
        self.positions[index] = tuple(parameters[:2])
        if index == 0 and self.pairs is None:
            self.sigma = float((parameters[3] + parameters[4]) * .5)

    def _batch(self, data):
        errors = np.geterr()
        if any(mode in {"call", "log"} for mode in errors.values()):
            self.disabled = True  # Arbitrary parent callbacks stay in-process.
            return
        if self.pairs is None:
            if self.sigma is None or not np.isfinite(self.sigma) or self.sigma <= 0:
                return
            # The exact pinned grid. These operations match its in-place scale;
            # every cache hit also checks the actual requested r/dr and position.
            apers, annuli = np.linspace(1.5, 6, 20), np.linspace(6, 15, 19)
            apers *= self.sigma
            annuli *= self.sigma
            self.pairs = [(r, dr) for r in apers for dr in annuli]
        if self.pool is None:
            context = multiprocessing.get_context("spawn")
            # RawArray uses an anonymous shared mmap. It has no named shared-
            # memory segment to leak if cancellation kills the whole job group.
            self.raw = context.RawArray("d", data.size)
            self.shared = np.frombuffer(self.raw, dtype=np.float64).reshape(data.shape)
            self.pool = ProcessPoolExecutor(max_workers=self.workers, mp_context=context,
                initializer=_initialize, initargs=(self.raw, data.shape))
        if self.shared.shape != data.shape:
            return
        np.copyto(self.shared, data, casting="no")
        tasks = [(index, *position, self.pairs, errors) for index, position in self.positions.items()
                 if np.isfinite(position).all()]
        for index, values, events in self.pool.map(_measure, tasks):
            position = self.positions[index]
            for pair, value in zip(self.pairs, values):
                self.results[(index, *position, *pair)] = value
            for method, args in events:
                getattr(self.log if method == "debug" else self.status, method)(*args)

    def __call__(self, data, starIndex, xc, yc, r=5, dr=5):
        if (self.disabled or sys._getframe(1).f_code is not self.caller_code
                or self.data_ref is None or self.data_ref() is not data
                or data.ndim != 2 or data.dtype != np.dtype(np.float64)
                or self.positions.get(starIndex) != (xc, yc)):
            return self.original(data, starIndex, xc, yc, r, dr)
        key = (starIndex, xc, yc, r, dr)
        if not self.results:
            try:
                self._batch(data)
            except (OSError, BrokenProcessPool) as error:
                self.log.warning(f"Parallel photometry unavailable; using EXOTIC's serial trials: {error}")
                self.close()
                self.disabled = True
        if key in self.results:
            return self.results[key]
        return self.original(data, starIndex, xc, yc, r, dr)

    def close(self):
        if self.pool:
            self.pool.shutdown(wait=True, cancel_futures=True)
        self.pool = self.shared = self.raw = None
        self.results.clear()


@contextmanager
def parallel_photometry(namespace, entry):
    original = namespace.get("aperPhot")
    if original is None or "plateStatus" not in namespace:
        yield
        return
    centroid = namespace["fit_centroid"]
    adapter = ParallelPhotometry(original, entry.__code__, namespace["plateStatus"], namespace["log"])
    namespace["aperPhot"] = adapter
    namespace["fit_centroid"] = adapter.track_centroid(centroid)
    try:
        yield
    finally:
        namespace["aperPhot"], namespace["fit_centroid"] = original, centroid
        adapter.close()
