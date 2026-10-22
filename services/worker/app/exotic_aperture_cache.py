"""Reuse exact aperture geometry; execute the pinned flux arithmetic unchanged."""
from functools import update_wrapper
from types import FunctionType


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
    """One geometry entry per worker; cutouts/backgrounds/fluxes are never cached.

    The pinned loop visits 19 annuli consecutively at each radius. Retaining only
    its most recent geometry bounds memory to one aperture and avoids depending
    on frame identity. Photutils still makes a fresh cutout from the current
    image on every call, including its original handling of image boundaries.
    """
    def __init__(self, original):
        self.original = original
        self.key = self.aperture = None

    def __call__(self, *, positions, r):
        try:
            if len(positions) != 1 or len(positions[0]) != 2:
                return self.original(positions=positions, r=r)
            # Preserve subpixel coordinates and signed zero exactly. These are
            # float64 scalars in the pinned reduction's private worker kernel.
            key = tuple(float(value).hex() for value in (*positions[0], r))
        except (TypeError, ValueError, OverflowError):
            return self.original(positions=positions, r=r)
        if key != self.key:
            aperture = _Aperture(self.original(positions=positions, r=r))
            self.key, self.aperture = key, aperture
        return self.aperture


def cached_aperture_kernel(original):
    """Scope geometry reuse to the original aperPhot body in a private worker."""
    factory = ExactApertureMasks(original.__globals__["CircularAperture"])
    namespace = {**original.__globals__, "CircularAperture": factory}
    kernel = FunctionType(original.__code__, namespace, original.__name__,
                          original.__defaults__, original.__closure__)
    kernel.__kwdefaults__ = original.__kwdefaults__
    update_wrapper(kernel, original)
    return kernel
