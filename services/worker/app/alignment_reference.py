"""Reuse exact Astroalign reference detections within one immutable sequence."""
import warnings

import numpy as np


class ReferenceAlignment:
    def __init__(self, image):
        import astroalign
        self.library = astroalign
        self.source = image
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
        except Exception:
            # Let the original call reproduce its original warning/error policy.
            pass

    def find(self, target):
        return self.library.find_transform(self.source, target)
