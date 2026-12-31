"""prove which modes survive clipping"""
import numpy as np

from .exotic_background_prefixes import PrefixStatistics


_SCALARS = (float, np.float64)


class FrameGrid:
    """one image with radii from exotic loop"""
    def __init__(self, mesh, radii, widths):
        self.mesh = mesh
        self.radii = radii
        self.inner, self.widths = radii + 2, widths
        self.outer = self.inner + widths
        self.boxes = np.round(self.outer).astype(int)
        self.capacity = int(self.boxes.max())
        self.stars = {}
        self.hits = 0
        self.apertures = {}
        self.reused_sums = 0

    def aperture(self, data, xc, yc, radius, width, factory):
        if type(radius) not in _SCALARS or not 0 < radius <= 128:
            return None
        background = self._background(data, xc, yc, radius + 2, width)
        if background is None or xc == 0 or yc == 0:
            return None
        key = (xc, yc)
        row = self.apertures.get(key)
        if row is None or row[0] != radius:
            if row is None and len(self.apertures) >= 16:
                return None
            mask = factory(positions=[key], r=radius).to_mask(method="exact")[0]
            cutout = mask.cutout(data)
            if cutout is None:
                return 0, background[0]
            try:
                #never retain the original science frame
                pixels = cutout.copy() if np.isfinite(cutout).all() else None
            except MemoryError:
                pixels = None
            row = self.apertures[key] = (radius, mask.data, pixels, {})
        _, weights, pixels, sums = row
        if pixels is None:
            return None
        mode = background[0]
        if mode not in sums:
            #preserve exact upstream arithmetic
            sums[mode] = (weights * (pixels - mode)).sum()
        else:
            self.reused_sums += 1
        self.hits += 1
        return sums[mode], mode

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
        value = self._background(data, xc, yc, r, dr)
        if value is not None:
            self.hits += 1
        return value

    def _background(self, data, xc, yc, r, dr):
        if (type(xc) not in _SCALARS or type(yc) not in _SCALARS
                or type(r) not in _SCALARS or type(dr) not in _SCALARS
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
        return self.stars[key].get((r, dr))

    def _measure(self, data, xc, yc, *, complete=False):
        xv, yv = self.mesh([xc, yc], self.capacity, maxx=data.shape[1], maxy=data.shape[0])
        rv = ((xv - xc) ** 2 + (yv - yc) ** 2) ** 0.5
        #only finite samples used for mode
        pixels = data[yv, xv]
        valid = ~np.isnan(pixels)
        if complete and not valid.all():
            #preserve canonical nan payloads only
            bits = pixels.view(np.dtype("u8").newbyteorder(pixels.dtype.byteorder))
            if np.any(bits[~valid] != np.uint64(0x7ff8000000000000)):
                return None
        stats = PrefixStatistics.build(data, xc, yc, self.capacity, xv[valid], yv[valid])
        if stats is None:
            return None if complete else {}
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
        bounded = (self.outer <= outside[self.boxes + 1]) & (finite > 0) & np.isfinite(modes)
        proven = bounded & (below <= rank)
        #retry uncertain boxes with annulus counts
        for i in np.flatnonzero(bounded & ~proven):
            mask = valid & (rv > self.inner[i]) & (rv < self.outer[i])
            proven[i] = np.count_nonzero(pixels[mask] < modes[i] + 2**-18) <= rank[i]
        if complete:
            return modes.reshape(20, 19) if proven.all() else None
        return {(self.inner[i], self.widths[i]): (modes[i], 0., total[i]) for i in np.flatnonzero(proven)}

    def _fluxes(self, data, xc, yc, modes, factory):
        import photutils
        from photutils.aperture import ApertureMask, BoundingBox, CircularAperture
        from photutils.geometry import circular_overlap_grid
        if (getattr(photutils, "__version__", None) != "2.0.2"
                or getattr(factory, "original", None) is not CircularAperture):
            return None
        radii = self.radii.reshape(20, 19)
        if not (radii == radii[:, :1]).all():
            return None
        ix, iy = int(np.round(xc)), int(np.round(yc))
        fluxes = np.empty_like(modes)
        for line, radius in enumerate(radii[:, 0]):
            #same photutils exact circle coordinates
            box = BoundingBox.from_float(xc - radius, xc + radius, yc - radius, yc + radius)
            #require previously verified image samples
            if (box.ixmin < ix - self.capacity or box.ixmax > ix + self.capacity + 1
                    or box.iymin < iy - self.capacity or box.iymax > iy + self.capacity + 1):
                return None
            ny, nx = box.shape
            weights = circular_overlap_grid(box.ixmin - .5 - xc, box.ixmax - .5 - xc,
                                            box.iymin - .5 - yc, box.iymax - .5 - yc,
                                            nx, ny, radius, 1, 1)
            cutout = ApertureMask(weights, box).cutout(data)
            if cutout is None:
                return None
            pixels, sums = cutout.copy(), {}
            for column, mode in enumerate(modes[line]):
                if mode not in sums:
                    #match the individual photutils reductions
                    sums[mode] = (weights * (pixels - mode)).sum()
                fluxes[line, column] = sums[mode]
        return fluxes

    def star(self, data, xc, yc, factory):
        if (type(xc) not in _SCALARS or type(yc) not in _SCALARS
                or not (0 < xc < data.shape[1] and 0 < yc < data.shape[0])):
            return None
        modes = self._measure(data, xc, yc, complete=True)
        if modes is None:
            return None
        fluxes = self._fluxes(data, xc, yc, modes, factory)
        if fluxes is None:
            return None
        return fluxes, modes

    @staticmethod
    def outputs(index, psf, aperture, count):
        if (type(index) is not int or index < 0 or type(psf) is not dict or type(aperture) is not dict
                or type(count) is not int or not 0 <= count <= 12):
            return None
        targets = []
        for i in range(count + 1):
            key = f"comp{i}" if i else "target"
            positions = psf.get(key)
            if (type(positions) is not np.ndarray or positions.shape[1:] != (7,)
                    or positions.dtype != np.float64 or index >= len(positions)):
                return None
            destinations = aperture.get(key), aperture.get(key + "_bg")
            if any(type(a) is not np.ndarray or a.shape != (len(positions), 20, 19)
                   or a.dtype != np.float64 or not a.flags.owndata or not a.flags.writeable
                   or not a.flags.c_contiguous for a in destinations):
                return None
            targets.append((*positions[index, :2], destinations))
        if len({id(out) for _, _, pair in targets for out in pair}) != 2 * len(targets):
            return None
        return targets

    def fill(self, data, index, psf, aperture, count, factory):
        targets = self.outputs(index, psf, aperture, count)
        if targets is None:
            return False
        #stage all stars before writing
        pending = []
        for xc, yc, destinations in targets:
            if np.isnan(xc):
                pending.extend((out, np.nan) for out in destinations)
                continue
            values = self.star(data, xc, yc, factory)
            if values is None:
                return False
            pending.extend(zip(destinations, values))
        for out, values in pending:
            out[index] = values
        return True
