"""Optional host batches of the same pinned WASM photometry kernel.

The browser retains the serial kernel. Server workers receive exact float64
bytes, and a batch with any warning or exception is evaluated serially instead,
so upstream diagnostics and failures occur in their original call order.
"""
import ast
import importlib.util
import json
from pathlib import Path
import sys
import weakref

import numpy as np

from .exotic_aperture_cache import cached_aperture_kernel


host_measure = None


def key(index, xc, yc, r, dr):
    return (int(index), *(float(value).hex() for value in (xc, yc, r, dr)))


class HostPhotometry:
    def __init__(self, original, caller_code):
        self.original = original
        self.caller_code = caller_code
        self.cached = cached_aperture_kernel(original, caller_code=self.__call__.__code__)
        self.data_ref = None
        self.results = {}

    def __call__(self, data, starIndex, xc, yc, r=5, dr=5):
        caller = sys._getframe(1)
        if caller.f_code is not self.caller_code:
            return self.original(data, starIndex, xc, yc, r, dr)
        if (host_measure is None or data.ndim != 2 or data.dtype.kind != 'f' or data.dtype.itemsize != 8
                or not data.flags.c_contiguous or not 256 * 1024 <= data.size <= 16 * 1024**2):
            return self.cached(data, starIndex, xc, yc, r, dr)
        if self.data_ref is None or self.data_ref() is not data:
            self.data_ref = weakref.ref(data)
            self.results = {}
            self.batch(data, caller.f_locals)
        found = self.results.get(key(starIndex, xc, yc, r, dr))
        return found if found is not None else self.cached(data, starIndex, xc, yc, r, dr)

    def batch(self, data, local):
        errors = np.geterr()
        if any(mode not in {'ignore', 'warn', 'raise'} for mode in errors.values()):
            return
        # Use the actual scaled grid and measured centroids, never infer a
        # grid from an earlier target fit or another frame's reference sigma.
        if not all(name in local for name in ('psf_data', 'i', 'apers', 'annuli', 'exotic_infoDict')):
            return
        apers, annuli = local['apers'], local['annuli']
        if np.shape(apers) != (20,) or np.shape(annuli) != (19,):
            return
        count = len(local['exotic_infoDict']['comp_stars']) + 1
        if not 2 <= count <= 32:
            return
        positions = []
        for index in range(count):
            name = 'target' if index == 0 else f'comp{index}'
            coordinates = local['psf_data'][name][local['i'], :2]
            if np.isfinite(coordinates).all():
                positions.append((index, *coordinates))
        if len(positions) < 2:
            return
        pairs = np.asarray([(r, dr) for r in apers for dr in annuli], dtype=np.float64)
        if not np.isfinite(pairs).all() or np.any(pairs <= 0):
            return
        coordinates = np.asarray(positions, dtype=np.float64)
        try:
            returned = host_measure(data, coordinates, pairs, json.dumps({'shape': list(data.shape), 'dtype': data.dtype.str, 'errors': errors}))
            if returned is None:
                return
            # JS typed arrays own their result bytes independently of the next batch.
            output = returned.to_py() if hasattr(returned, 'to_py') else returned
            values = np.frombuffer(output, dtype=np.float64)
        except Exception:
            # An optional transport can fail; the unchanged serial call still
            # decides whether the scientific operation itself succeeds.
            return
        if values.size != len(positions) * len(pairs) * 2:
            return
        values = values.reshape(len(positions), len(pairs), 2)
        self.results = {key(index, xc, yc, r, dr): tuple(values[star, trial])
                        for star, (index, xc, yc) in enumerate(positions)
                        for trial, (r, dr) in enumerate(pairs)}


class _Events:
    def __init__(self):
        self.emitted = False

    def skyBackgroundWarning(self, *_args):
        self.emitted = True

    def debug(self, *_args):
        self.emitted = True


def worker_kernel():
    """Load only the pinned pure photometry bodies; no CLI or network setup."""
    from photutils.aperture import CircularAperture
    from scipy.stats import mode
    events = _Events()
    source = Path(importlib.util.find_spec('exotic.exotic').origin)
    names = {'mesh_box', 'aperPhot', 'skybg_phot'}
    body = [node for node in ast.parse(source.read_text()).body
            if isinstance(node, ast.FunctionDef) and node.name in names]
    if {node.name for node in body} != names:
        raise RuntimeError('The pinned photometry helpers are unavailable')
    namespace = dict(np=np, CircularAperture=CircularAperture, mode=mode, plateStatus=events, log=events)
    exec(compile(ast.Module(body=body, type_ignores=[]), str(source), 'exec'), namespace)

    def measure(pixels, coordinates, pairs):
        events.emitted = False
        values = np.empty((len(coordinates), len(pairs), 2), dtype=np.float64)
        for star, (index, xc, yc) in enumerate(coordinates):
            for trial, (r, dr) in enumerate(pairs):
                values[star, trial] = kernel(pixels, int(index), xc, yc, r, dr)
        return values

    kernel = cached_aperture_kernel(namespace['aperPhot'], caller_code=measure.__code__, batch_grid=True)
    return measure, events
