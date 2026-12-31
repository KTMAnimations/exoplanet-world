"""reuse aperture geometry, same flux arithmetic"""
import ast
import hashlib
import sys
from functools import update_wrapper
from types import FunctionType
from collections import OrderedDict

import numpy as np


class _Aperture:
    def __init__(self, original):
        self.original = original
        self.masks = None

    def to_mask(self, method="exact", **kwargs):
        if method != "exact" or kwargs:
            return self.original.to_mask(method=method, **kwargs)
        if self.masks is None:
            self.masks = self.original.to_mask(method="exact")
        return self.masks


class ExactApertureMasks:
    """bounded geometry reuse across stars"""
    def __init__(self, original):
        self.original = original
        self.cache = OrderedDict()

    def __call__(self, *, positions, r):
        try:
            if len(positions) != 1 or len(positions[0]) != 2:
                return self.original(positions=positions, r=r)
            #keep subpixel coords and signed zero
            key = tuple(float(value).hex() for value in (*positions[0], r))
        except (TypeError, ValueError, OverflowError):
            return self.original(positions=positions, r=r)
        if key not in self.cache:
            self.cache[key] = _Aperture(self.original(positions=positions, r=r))
            if len(self.cache) > 16:
                self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        return self.cache[key]


def _grid_kernel(kernel, background, factory):
    def aperture(data, starIndex, xc, yc, r=5, dr=5):
        result = background.aperture(data, xc, yc, r, dr, factory)
        if result is not None:
            return result
        return kernel(data, starIndex, xc, yc, r, dr)

    background.adapter_code = aperture.__code__
    return FunctionType(aperture.__code__, kernel.__globals__, kernel.__name__,
                        kernel.__defaults__, aperture.__closure__)


def cached_aperture_kernel(original, *, caller_code=None, batch_grid=False):
    """scope geometry reuse to aperphot body"""
    factory = ExactApertureMasks(original.__globals__["CircularAperture"])
    namespace = {**original.__globals__, "CircularAperture": factory}
    if caller_code is not None:
        from .exotic_background_cache import FrameBackground
        from .exotic_unused_scatter import discards_scatter
        background = namespace['skybg_phot']
        #same pin guarantees rectangular mesh
        verified_pair = discards_scatter(original, background)
        namespace['skybg_phot'] = FrameBackground(background, caller_code,
                                                 discard_scatter=verified_pair,
                                                 reuse_sorted_boxes=verified_pair, batch_grid=batch_grid)
    kernel = FunctionType(original.__code__, namespace, original.__name__,
                          original.__defaults__, original.__closure__)
    if caller_code is not None and batch_grid and verified_pair:
        kernel = _grid_kernel(kernel, namespace["skybg_phot"], factory)
        kernel._frame_grid = namespace["skybg_phot"], factory
    kernel.__kwdefaults__ = original.__kwdefaults__
    update_wrapper(kernel, original)
    return kernel


def add_frame_grid(registration):
    #guard only the pinned measurement loop
    for position, loop in enumerate(registration.body):
        if (isinstance(loop, ast.For) and ast.unparse(loop.iter) == "enumerate(apers)"
                and hashlib.sha256(ast.dump(loop).encode()).hexdigest()
                == "ec1ad94c1440617fe6876e447082ea99cd4d4361ca3f8a9d016a9c29560a7791"):
            check = ast.parse("not _measure_apertures(aperPhot, imageData, i, psf_data, aper_data,"
                              " len(exotic_infoDict['comp_stars']))", mode="eval").body
            ast.increment_lineno(check, loop.lineno - 1)
            registration.body[position] = ast.copy_location(ast.If(test=check, body=[loop], orelse=[]), loop)
            return


def _measure_grid(kernel, data, caller, *, frame=None, position=None):
    pair = getattr(kernel, "_frame_grid", None)
    if type(pair) is not tuple or len(pair) != 2:
        return None
    background, factory = pair
    if caller.f_code is not background.caller_code:
        return None
    try:
        grid = background.frame_grid(data, caller)
        if grid is not None:
            with np.errstate(divide="raise", over="raise", invalid="raise"):
                if position is not None:
                    return grid.star(data, *position, factory)
                return grid.fill(data, *frame, factory)
    except (ImportError, MemoryError, OverflowError, ValueError, TypeError, IndexError, FloatingPointError):
        pass  #retry with the original aperture loop
    return None


def measure_frame(kernel, data, index, psf, aperture, count):
    caller = sys._getframe(1)
    batch = getattr(kernel, "_frame_batch", None)
    if batch is not None:
        try:
            if batch(data, caller, index, psf, aperture, count):
                return True
        except (MemoryError, OverflowError, ValueError, TypeError, IndexError, KeyError, FloatingPointError):
            pass  #try the serial frame grid
    return _measure_grid(kernel, data, caller, frame=(index, psf, aperture, count))


def measure_star(kernel, data, xc, yc):
    return _measure_grid(kernel, data, sys._getframe(1), position=(xc, yc))
