"""reuse aperture geometry, same flux arithmetic"""
from functools import update_wrapper
from types import FunctionType
from collections import OrderedDict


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
    kernel.__kwdefaults__ = original.__kwdefaults__
    update_wrapper(kernel, original)
    return kernel
