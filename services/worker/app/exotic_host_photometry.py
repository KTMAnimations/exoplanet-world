"""optional host batches of wasm photometry kernel"""
import ast
from functools import cached_property
import importlib.util
import json
from pathlib import Path
import sys
import weakref

import numpy as np

from .exotic_aperture_cache import cached_aperture_kernel, measure_star


host_measure = None


def key(index, xc, yc, r, dr):
    return (int(index), *(float(value).hex() for value in (xc, yc, r, dr)))


def star_windows(data, coordinates, pairs):
    """copy only verified interior aperture neighborhoods"""
    if (type(data) is not np.ndarray or data.size < 1024 ** 2 or max(data.shape) > 65536
            or np.__version__ != "1.26.4" or np.any(pairs <= 0) or not np.isfinite(pairs).all()):
        return data, coordinates
    outer = np.max(pairs[:, 0] + 2 + pairs[:, 1])
    if not 0 < outer <= 128:
        return data, coordinates
    margin = int(np.ceil(outer)) + 2
    size = 2 * margin + 2
    xy = coordinates[:, 1:]
    if (not np.isfinite(xy).all() or np.any(xy < margin) or np.any(xy >= data.shape[::-1])
            or len(xy) * size ** 2 > data.size // 2):
        return data, coordinates
    #even origins preserve half pixel rounding
    origins = 2 * np.floor((xy - margin) / 2)
    if np.any(origins + size > data.shape[::-1]):
        return data, coordinates
    shifted = coordinates.copy()
    shifted[:, 1:] -= origins
    local = shifted[:, 1:]
    if not np.array_equal(np.round(xy) - origins, np.round(local)):
        return data, coordinates
    #verify every photutils bounding edge
    radii = np.unique(pairs[:, 0])[:, None, None]
    for signed, rounding in ((-radii, np.floor), (radii, np.ceil)):
        bounds = rounding(xy + signed + .5)
        moved = rounding(local + signed + .5)
        if (not np.array_equal(bounds - origins, moved)
                or not np.array_equal(bounds - .5 - xy, moved - .5 - local)):
            return data, coordinates
    packed = np.empty((len(xy), size, size), dtype=data.dtype)
    for tile, (x, y) in zip(packed, origins.astype(np.intp), strict=True):
        tile[:] = data[y:y + size, x:x + size]
    return packed, shifted


class HostPhotometry:
    def __init__(self, original, caller_code):
        self.original = original
        self.caller_code = caller_code
        self.cached = cached_aperture_kernel(original, caller_code=self.__call__.__code__)
        self.data_ref = None
        self.results = {}

    @cached_property
    def _frame_grid(self):
        #retain serial fallback on constrained hosts
        kernel = cached_aperture_kernel(self.original, caller_code=self.caller_code, batch_grid=True)
        return getattr(kernel, "_frame_grid", None)

    @staticmethod
    def _eligible(data):
        return (host_measure is not None and data.ndim == 2 and data.dtype.kind == 'f' and data.dtype.itemsize == 8
                and data.flags.c_contiguous and 256 * 1024 <= data.size <= 16 * 1024**2)

    def _frame_batch(self, data, caller, index, psf, aperture, count):
        if caller.f_code is not self.caller_code or type(data) is not np.ndarray or not self._eligible(data):
            return False
        local = caller.f_locals
        if (local.get('psf_data') is not psf or local.get('aper_data') is not aperture
                or local.get('i') is not index or 'exotic_infoDict' not in local
                or len(local['exotic_infoDict']['comp_stars']) != count):
            return False
        from .exotic_background_grid import FrameGrid
        targets = FrameGrid.outputs(index, psf, aperture, count)
        if targets is None or any(not np.isnan(x) and not np.isfinite([x, y]).all() for x, y, _ in targets):
            return False
        self.data_ref = weakref.ref(data)
        self.results = {}
        return self.batch(data, local, targets)

    def __call__(self, data, starIndex, xc, yc, r=5, dr=5):
        caller = sys._getframe(1)
        if caller.f_code is not self.caller_code:
            return self.original(data, starIndex, xc, yc, r, dr)
        if not self._eligible(data):
            return self.cached(data, starIndex, xc, yc, r, dr)
        if self.data_ref is None or self.data_ref() is not data:
            self.data_ref = weakref.ref(data)
            self.results = {}
            self.batch(data, caller.f_locals)
        found = self.results.get(key(starIndex, xc, yc, r, dr))
        return found if found is not None else self.cached(data, starIndex, xc, yc, r, dr)

    def batch(self, data, local, targets=None):
        errors = np.geterr()
        if any(mode not in {'ignore', 'warn', 'raise'} for mode in errors.values()):
            return
        #use scaled grid and measured centroids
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
            pixels, centers = star_windows(data, coordinates, pairs)
            returned = host_measure(pixels, centers, pairs, json.dumps({'shape': list(pixels.shape), 'dtype': pixels.dtype.str, 'errors': errors}))
            if returned is None:
                return
            #typed arrays own their result bytes
            output = returned.to_py() if hasattr(returned, 'to_py') else returned
            values = np.frombuffer(output, dtype=np.float64)
        except Exception:
            #transport failure falls back to serial call
            return
        if values.size != len(positions) * len(pairs) * 2:
            return
        values = values.reshape(len(positions), len(pairs), 2)
        if targets is not None:
            measured = np.full((len(targets), 20, 19, 2), np.nan)
            measured[[index for index, _, _ in positions]] = values.reshape(-1, 20, 19, 2)
            for (_, _, destinations), rows in zip(targets, measured):
                for out, channel in zip(destinations, rows.transpose(2, 0, 1)):
                    out[local['i']] = channel
            return True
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
    """load pure photometry bodies only"""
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
            frame = pixels[star] if pixels.ndim == 3 else pixels
            measured = measure_star(kernel, frame, xc, yc)
            if measured is not None:
                values[star, :, 0] = measured[0].ravel()
                values[star, :, 1] = measured[1].ravel()
                continue
            for trial, (r, dr) in enumerate(pairs):
                values[star, trial] = kernel(frame, int(index), xc, yc, r, dr)
        return values

    kernel = cached_aperture_kernel(namespace['aperPhot'], caller_code=measure.__code__, batch_grid=True)
    return measure, events
