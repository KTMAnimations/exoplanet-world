"""Reuse exact aperture geometry; execute the pinned flux arithmetic unchanged."""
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
    """Bounded geometry reuse across the target and comparison stars.

    The pinned loop visits 19 annuli at each radius, interleaving its stars.
    Sixteen geometries cover those stars without depending on frame identity.
    Photutils still makes a fresh cutout from the current image on every call,
    including its original handling of image boundaries.
    """
    def __init__(self, original):
        self.original = original
        self.cache = OrderedDict()

    def __call__(self, *, positions, r):
        try:
            if len(positions) != 1 or len(positions[0]) != 2:
                return self.original(positions=positions, r=r)
            # Preserve subpixel coordinates and signed zero exactly. These are
            # float64 scalars in the pinned reduction's private worker kernel.
            key = tuple(float(value).hex() for value in (*positions[0], r))
        except (TypeError, ValueError, OverflowError):
            return self.original(positions=positions, r=r)
        if key not in self.cache:
            self.cache[key] = _Aperture(self.original(positions=positions, r=r))
            if len(self.cache) > 16:
                self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        return self.cache[key]


def cached_aperture_kernel(original, *, caller_code=None, batch_grid=False):
    """Scope geometry reuse to the original aperPhot body in a private worker."""
    factory = ExactApertureMasks(original.__globals__["CircularAperture"])
    namespace = {**original.__globals__, "CircularAperture": factory}
    if caller_code is not None:
        from .exotic_background_cache import FrameBackground
        from .exotic_unused_scatter import discards_scatter
        background = namespace['skybg_phot']
        # The same source pin also guarantees skybg_phot's rectangular mesh.
        verified_pair = discards_scatter(original, background)
        namespace['skybg_phot'] = FrameBackground(background, caller_code,
                                                 discard_scatter=verified_pair,
                                                 reuse_sorted_boxes=verified_pair, batch_grid=batch_grid)
    kernel = FunctionType(original.__code__, namespace, original.__name__,
                          original.__defaults__, original.__closure__)
    kernel.__kwdefaults__ = original.__kwdefaults__
    update_wrapper(kernel, original)
    return kernel
