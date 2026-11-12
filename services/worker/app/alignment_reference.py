"""Reuse exact Astroalign reference detections and patterns within one sequence."""
import warnings
from types import FunctionType

import numpy as np


class ReferenceAlignment:
    def __init__(self, image):
        import astroalign
        self.library = astroalign
        self.source = image
        self._find = None
        # This is the source branch of the pinned implementation's public
        # find_transform. Other versions/types retain the ordinary image path.
        if (getattr(astroalign, '__version__', None) != '2.6.2'
                or type(image) is not np.ndarray or image.ndim != 2 or image.shape[1] <= 2):
            return
        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always')
                points = astroalign._find_sources(
                    astroalign._bw(astroalign._data(image)), detection_sigma=5,
                    min_area=5, mask=astroalign._mask(image))[:50]
            if caught or points.ndim != 2 or points.shape[1] != 2 or len(points) < 3 or not np.isfinite(points).all():
                return
            # find_transform copies its coordinate input before using it. No
            # match settings, RANSAC draws, target detection or fitting change.
            points.flags.writeable = False
            self.source = points
            find = astroalign.find_transform
            generate = astroalign._generate_invariants
            # Scope the cache to this immutable reference and this function;
            # never patch Astroalign's module or share another observation's data.
            if not isinstance(find, FunctionType) or find.__globals__.get("_generate_invariants") is not generate:
                return
            if (points.dtype != np.dtype("float64") or np.any(points < 0) or np.any(points > 1e6)
                    or np.any((points != 0) & (points < 1e-10))
                    or len({tuple(row) for row in points}) != len(points)):
                return
            self._pattern_settings = self._settings()
            key = points.tobytes()
            cached = None

            def invariants(control):
                nonlocal cached
                if control.shape != points.shape or control.dtype != points.dtype or control.tobytes() != key:
                    return generate(control)
                if cached is None:
                    cached = tuple(value.copy() for value in generate(control))
                # KDTree and matching get private arrays, as with the ordinary call.
                return tuple(value.copy() for value in cached)
            self._find = FunctionType(find.__code__, {**find.__globals__, "_generate_invariants": invariants},
                                      find.__name__, find.__defaults__, find.__closure__)
            self._find.__kwdefaults__ = find.__kwdefaults__
            self._original_find = find
            self._original_generate = generate
        except Exception:
            # Let the original call reproduce its original warning/error policy.
            pass

    def _settings(self):
        return tuple(getattr(self.library, name) for name in (
            "NUM_NEAREST_NEIGHBORS", "_arrangetriplet", "_invariantfeatures",
            "_find_sources", "_ransac", "_MatchTransform", "matrix_transform",
            "MIN_MATCHES_FRACTION", "PIXEL_TOL", "_np"))

    def find(self, target):
        if (self._find is not None and self.library.find_transform is self._original_find
                and self.library._generate_invariants is self._original_generate
                and self._settings() == self._pattern_settings):
            return self._find(self.source, target)
        return self.library.find_transform(self.source, target)
