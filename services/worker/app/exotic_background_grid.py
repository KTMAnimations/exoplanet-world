"""prove which modes survive clipping"""
import numpy as np

from .exotic_background_prefixes import PrefixStatistics


class FrameGrid:
    """one image with radii from exotic loop"""
    def __init__(self, mesh, radii, widths):
        self.mesh = mesh
        self.inner, self.widths = radii + 2, widths
        self.outer = self.inner + widths
        self.boxes = np.round(self.outer).astype(int)
        self.capacity = int(self.boxes.max())
        self.stars = {}
        self.hits = 0

    @classmethod
    def from_frame(cls, mesh, local):
        #browser and server get same flattened pairs
        apers, annuli, pairs = local.get("apers"), local.get("annuli"), local.get("pairs")
        if (type(apers) is np.ndarray and type(annuli) is np.ndarray
                and apers.shape == (20,) and annuli.shape == (19,)
                and apers.dtype == annuli.dtype == np.float64):
            radii, widths = np.repeat(apers, 19), np.tile(annuli, 20)
        elif type(pairs) is np.ndarray and pairs.shape == (380, 2) and pairs.dtype == np.float64:
            radii, widths = pairs.T
        else:
            return None
        if not all(np.isfinite(v).all() and v.min() > 0 and v.max() <= 128 for v in (radii, widths)):
            return None
        return cls(mesh, radii, widths) if radii.max() + 2 + widths.max() <= 128 else None

    def get(self, data, star, xc, yc, r, dr):
        if (any(type(v) not in (float, np.float64) for v in (xc, yc, r, dr))
                or not 0 <= xc < data.shape[1] or not 0 <= yc < data.shape[0]):
            return None
        key = (xc, yc)
        if key not in self.stars:
            if len(self.stars) >= 32:
                return None
            try:
                self.stars[key] = self._measure(data, xc, yc)
            except MemoryError:
                self.stars[key] = {}
        value = self.stars[key].get((r, dr))
        if value is not None:
            self.hits += 1
        return value

    def _measure(self, data, xc, yc):
        xv, yv = self.mesh([xc, yc], self.capacity, maxx=data.shape[1], maxy=data.shape[0])
        rv = ((xv - xc) ** 2 + (yv - yc) ** 2) ** 0.5
        #only finite samples used for mode
        valid = ~np.isnan(data[yv, xv])
        stats = PrefixStatistics.build(data, xc, yc, self.capacity, xv[valid], yv[valid])
        if stats is None:
            return {}
        #check no outside pixel enters annulus
        ring = np.maximum(abs(xv - int(np.round(xc))), abs(yv - int(np.round(yc))))
        outside = np.full(self.capacity + 2, np.inf)
        np.minimum.at(outside, ring.ravel(), rv.ravel())
        outside = np.minimum.accumulate(outside[::-1])[::-1]

        def counts(distances):
            ordered = np.sort(distances.ravel())
            return (np.searchsorted(ordered, self.outer, side="left")
                    - np.searchsorted(ordered, self.inner, side="right"))

        total = counts(rv)
        finite = total if valid.all() else counts(rv[valid])
        modes, _, below = stats[self.boxes].T
        #same rank bound as retained_mode
        rank = np.maximum(0, (99 * (finite - 1)) // 100 - 1)
        proven = ((self.outer <= outside[self.boxes + 1]) & (finite > 0)
                  & np.isfinite(modes) & (below <= rank))
        return {(self.inner[i], self.widths[i]): (modes[i], 0., total[i]) for i in np.flatnonzero(proven)}
