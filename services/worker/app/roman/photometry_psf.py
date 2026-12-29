"""Native detector point responses and blind peak measurements for Roman WFI.

Pixel coordinates are zero-based. The response returned by every model is
already integrated over a detector pixel. Never bin an ePSF a second time.
"""

from __future__ import annotations

import copy
import hashlib
import io
import re
from dataclasses import dataclass, field, is_dataclass, replace
from pathlib import Path

import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree
from scipy.special import ndtr


def gaussian(dx, dy, sigma):
    """Integrate a unit-area circular Gaussian over each unit square."""
    gx = ndtr((dx + 0.5) / sigma) - ndtr((dx - 0.5) / sigma)
    gy = ndtr((dy + 0.5) / sigma) - ndtr((dy - 0.5) / sigma)
    return gx * gy


@dataclass(frozen=True)
class GaussianPSF:
    sigma: float
    provenance: dict = field(default_factory=dict)

    def __post_init__(self):
        if not np.isfinite(self.sigma) or self.sigma <= 0:
            raise ValueError("Gaussian width must be finite and positive.")
        object.__setattr__(
            self,
            "provenance",
            {
                "model": "supplied_gaussian",
                **self.provenance,
                "sigma_px": float(self.sigma),
            },
        )

    def evaluate(self, dx, dy, x, y):
        return gaussian(dx, dy, self.sigma)


@dataclass(frozen=True, eq=False)
class EffectivePSF:
    """Cubic-interpolated ePSFs, bilinear in detector position.

    `samples` axes are field Y, field X, supersampled Y, supersampled X.
    The central element is the pixel response at zero displacement. Nodes
    in the field must be sorted. Positions beyond the last node use that node.
    """

    samples: np.ndarray
    field_x: np.ndarray
    field_y: np.ndarray
    oversampling: int
    provenance: dict = field(default_factory=dict)

    def __post_init__(self):
        s = np.asarray(self.samples, dtype=float)
        x, y = np.asarray(self.field_x, float), np.asarray(self.field_y, float)
        if (
            x.ndim != 1
            or y.ndim != 1
            or not len(x)
            or not len(y)
            or s.ndim != 4
            or s.shape[:2] != (len(y), len(x))
            or not np.isfinite(s).all()
            or not np.isfinite(x).all()
            or not np.isfinite(y).all()
            or np.any(np.diff(x) <= 0)
            or np.any(np.diff(y) <= 0)
            or not isinstance(self.oversampling, (int, np.integer))
            or self.oversampling < 1
            or np.any(s.sum(axis=(2, 3)) <= 0)
            or any(k % 2 != 1 or k < 4 * self.oversampling for k in s.shape[2:])
        ):
            raise ValueError("Invalid Roman ePSF grid or node ordering.")
        coeff = np.empty_like(s)
        for j, i in np.ndindex(s.shape[:2]):
            coeff[j, i] = ndimage.spline_filter(s[j, i], order=3)
        digest = hashlib.sha256(
            np.asarray([*s.shape, self.oversampling], dtype="<u8").tobytes()
        )
        for values in (x, y, s):
            digest.update(np.asarray(values, dtype="<f8").tobytes())
        object.__setattr__(
            self,
            "provenance",
            {
                "model": "supplied_epsf",
                **self.provenance,
                "oversampling": int(self.oversampling),
                "grid_sha256": digest.hexdigest(),
            },
        )
        object.__setattr__(self, "_coefficients", coeff)
        object.__setattr__(self, "samples", s)
        object.__setattr__(self, "field_x", x)
        object.__setattr__(self, "field_y", y)

    @staticmethod
    def _nodes(field, pos):
        if len(field) == 1:
            return [(np.zeros(pos.shape, dtype=int), np.ones_like(pos))]
        lo = np.clip(np.searchsorted(field, pos) - 1, 0, len(field) - 2)
        frac = np.clip((pos - field[lo]) / (field[lo + 1] - field[lo]), 0, 1)
        return [(lo, 1.0 - frac), (lo + 1, frac)]

    def evaluate(self, dx, dy, x, y):
        """Evaluate one row per field position and one column per pixel."""
        dx, dy = np.broadcast_arrays(dx, dy)
        x, y = np.broadcast_arrays(np.atleast_1d(x), np.atleast_1d(y))
        if x.ndim != 1 or (x.size > 1 and dx.shape[0] != x.size):
            raise ValueError("PSF row count must match detector positions.")
        size = self.samples.shape[-2:]
        coords = np.array(
            [
                dy.reshape(x.size, -1) * self.oversampling + size[0] // 2,
                dx.reshape(x.size, -1) * self.oversampling + size[1] // 2,
            ]
        )
        out = np.zeros(coords.shape[1:])
        for ix, wx in self._nodes(self.field_x, x):
            for iy, wy in self._nodes(self.field_y, y):
                node = iy * len(self.field_x) + ix
                weights = wx * wy
                for k in np.unique(node):
                    rows = (node == k) & (weights > 0)
                    j, i = divmod(int(k), len(self.field_x))
                    out[rows] += weights[rows, None] * ndimage.map_coordinates(
                        self._coefficients[j, i],
                        coords[:, rows],
                        order=3,
                        prefilter=False,
                        mode="constant",
                        cval=0.0,
                    )
        return out.reshape(dx.shape)

    @classmethod
    def from_stdpsf(cls, path: str | Path, *, detector: str, band: str):
        """Load RST1PASS 4x STDPSFs, preserving the library normalization.

        Use a caller-supplied local file. Detector/filter identity is checked
        against the internal CAR identifier, independent of the file name.
        """
        from astropy.io import fits

        content = Path(path).read_bytes()
        with fits.open(io.BytesIO(content), memmap=False) as hdul:
            header = hdul[0].header
            if "NXPSFS" not in header or "NYPSFS" not in header:
                raise ValueError("Missing RST1PASS grid dimensions.")
            nx, ny = int(header["NXPSFS"]), int(header["NYPSFS"])
            raw = np.asarray(hdul[0].data, dtype=float)
            if raw.shape != (ny * nx, 101, 101) or nx < 1 or ny < 1:
                raise ValueError("Expected an RST1PASS 101 x 101 STDPSF library.")
            try:
                field_x = [header[f"IPSFX{i + 1:02}"] for i in range(nx)]
                field_y = [header[f"JPSFY{i + 1:02}"] for i in range(ny)]
            except KeyError as exc:
                raise ValueError("Missing RST1PASS grid positions.") from exc
            identity = re.search(
                r"([A-Z]\d{3})_(WFI\d{2})", str(header.get("COMMENT", ""))
            )
            if identity is None:
                raise ValueError(
                    "No internal WFI detector and filter in STDPSF header."
                )
            lib_band, lib_detector = identity.groups()
            if lib_detector != detector or lib_band[1:] != band[1:]:
                raise ValueError(
                    "Detector or filter does not match the supplied STDPSF."
                )
        return cls(
            raw.reshape(ny, nx, 101, 101),
            field_x,
            field_y,
            4,
            {
                "model": "rst1pass_stdpsf",
                "sha256": hashlib.sha256(content).hexdigest(),
                "library_band": lib_band,
                "filter": band,
                "detector": detector,
                "oversampling": 4,
                "field_nodes": [nx, ny],
                "normalization": "library",
            },
        )


def supplied_psf(psf, frame):
    if isinstance(psf, (Path, str)):
        return EffectivePSF.from_stdpsf(psf, detector=frame.detector, band=frame.filter)
    if not isinstance(psf, (GaussianPSF, EffectivePSF)):
        raise TypeError("Expected an EffectivePSF, GaussianPSF or local STDPSF path.")
    for key, expected in [("detector", frame.detector), ("filter", frame.filter)]:
        if psf.provenance.get(key, expected) != expected:
            raise ValueError("Detector or filter does not match the supplied PSF.")
    return psf


def inject_frame(
    frame, *, x: float, y: float, flux: float, sigma_px: float = 0.7, psf=None
):
    """Return a new frame with an added noiseless signed source in image units.

    A Gaussian's flux is the integral over the infinite plane. A supplied ePSF
    retains its own flux scale. Light beyond the detector is not redistributed.
    DQ, masks and noise are untouched so the caller controls the noise model.
    """
    if not np.isfinite([x, y, flux, sigma_px]).all() or sigma_px <= 0:
        raise ValueError(
            "Injection requires finite coordinates, flux and positive width."
        )
    data = np.asarray(frame.data, dtype=float).copy()
    if psf is None:
        model = GaussianPSF(sigma_px, {"model": "injected_gaussian"})
    else:
        model = supplied_psf(psf, frame)
    if isinstance(model, EffectivePSF):
        radius = np.ceil(max(model.samples.shape[-2:]) / (2 * model.oversampling))
    else:
        radius = np.ceil(8 * model.sigma + 1)
    x0, x1 = (
        max(0, int(np.floor(x - radius))),
        min(data.shape[1], int(np.ceil(x + radius + 1))),
    )
    y0, y1 = (
        max(0, int(np.floor(y - radius))),
        min(data.shape[0], int(np.ceil(y + radius + 1))),
    )
    if x0 >= x1 or y0 >= y1:
        raise ValueError("Injection is entirely off the detector.")
    gy, gx = np.mgrid[y0:y1, x0:x1]
    data[y0:y1, x0:x1] += flux * model.evaluate(gx - x, gy - y, x, y)
    if is_dataclass(frame):
        return replace(frame, data=data)
    result = copy.copy(frame)
    result.data = data
    return result


@dataclass(frozen=True)
class Peaks:
    xy: np.ndarray
    power: np.ndarray
    snr: np.ndarray

    def subset(self, idx):
        return Peaks(self.xy[idx], self.power[idx], self.snr[idx])


def pixels(frame, xy, radius, *, dq=False):
    """Read postage stamps without wrapping a detector edge onto the other side."""
    gy, gx = np.mgrid[-radius : radius + 1, -radius : radius + 1]
    centers = np.floor(xy + 0.5).astype(int)
    iy = centers[:, 1, None] + gy.ravel()
    ix = centers[:, 0, None] + gx.ravel()
    height, width = frame.data.shape
    # A centroid can move across a rounding boundary even if the original
    # integer peak was safe. Keep the requested offsets. Samples outside the
    # array always have zero weight, DO_NOT_USE and no fabricated flux.
    edge = (ix < 0) | (iy < 0) | (ix >= width) | (iy >= height)
    sy, sx = (np.where(edge, 0, i) for i in (iy, ix)) if edge.any() else (iy, ix)
    data, err = frame.data[sy, sx].astype(float), frame.err[sy, sx].astype(float)
    flags = frame.dq[sy, sx]
    flags[edge] = 1
    good = (
        frame.usable[sy, sx]
        & ((flags & 1) == 0)
        & np.isfinite(data)
        & np.isfinite(err)
        & (err > 0)
    )
    return (
        ix - xy[:, 0, None],
        iy - xy[:, 1, None],
        np.where(good, data, 0.0),
        np.where(good, err, np.inf),
        flags if dq else None,
    )


def find_peaks(frame, *, threshold=6.0) -> Peaks:
    """Tile-local robust backgrounds and maxima, then reject single-pixel spikes."""
    chunks = []
    height, width = frame.data.shape
    tile = 256
    for y in range(3, height - 3, tile):
        for x in range(3, width - 3, tile):
            region = np.s_[
                y - 1 : min(y + tile + 1, height - 2),
                x - 1 : min(x + tile + 1, width - 2),
            ]
            ok = frame.usable[region] & np.isfinite(frame.data[region])
            data = np.where(ok, frame.data[region], -np.inf)
            sample = data[::2, ::2]
            sample = sample[np.isfinite(sample)]
            if sample.size < 16:
                continue
            sky = np.median(sample)
            scatter = 1.4826 * np.median(np.abs(sample - sky))
            significant = (data - sky) > threshold * np.maximum(
                0.5 * scatter, frame.err[region]
            )
            maxima = significant & (data == ndimage.maximum_filter(data, size=3))
            # Quantized detector samples can have two or four equally bright
            # adjacent pixels. Break ties in scan order, including tile halos.
            core = data[1:-1, 1:-1]
            earlier = (
                (core == data[:-2, :-2])
                | (core == data[:-2, 1:-1])
                | (core == data[:-2, 2:])
                | (core == data[1:-1, :-2])
            )
            py, px = np.where(maxima[1:-1, 1:-1] & ~earlier)
            if len(px):
                chunks.append(np.column_stack((px + x, py + y)))
    if not chunks:
        return Peaks(np.empty((0, 2)), np.empty(0), np.empty(0))
    positions = []
    powers = []
    snrs = []
    points = np.concatenate(chunks)
    for idx in range(0, len(points), 4096):
        xy = points[idx : idx + 4096]
        dx, dy, data, err, _ = pixels(frame, xy, 2)
        outer = np.maximum(abs(dx[0]), abs(dy[0])) == 2
        ok = np.isfinite(err)
        # Avoid biased centroids around saturated cores, bad columns and jumps.
        clean = np.all(ok[:, ~outer], axis=1) & (ok.sum(axis=1) >= 21)
        sky = np.ma.median(
            np.ma.array(data[:, outer], mask=~ok[:, outer]), axis=1
        ).filled(0)
        core = np.maximum(data - sky[:, None], 0.0)
        core[~ok | outer[None, :]] = 0.0
        total = np.maximum(core.sum(axis=1), 1e-20)
        fraction = core[:, 12] / total
        clean &= (fraction > 0.115) & (fraction < 0.89)
        shift = (
            np.column_stack(((core * dx).sum(axis=1), (core * dy).sum(axis=1)))
            / total[:, None]
        )
        positions.append((xy + shift)[clean])
        powers.append(total[clean])
        snrs.append((total / np.linalg.norm(err[:, ~outer], axis=1))[clean])
    return Peaks(
        np.concatenate(positions), np.concatenate(powers), np.concatenate(snrs)
    )


def _axis(delta, sigma):
    plus, minus = (delta + 0.5) / sigma, (delta - 0.5) / sigma
    fp = np.exp(-0.5 * plus**2) / np.sqrt(2.0 * np.pi)
    fm = np.exp(-0.5 * minus**2) / np.sqrt(2.0 * np.pi)
    return ndtr(plus) - ndtr(minus), (fm - fp) / sigma, (minus * fm - plus * fp) / sigma


def _fit_isolated(frame, refs):
    """Fit centers, sky, amplitude and detector-integrated width jointly."""
    dx, dy, data, err, _ = pixels(frame, refs.xy, 3)
    valid = np.isfinite(err).sum(axis=1) >= 37
    # A few noisy, uncatalogued stars in the wings must not pull the
    # photocenter of an otherwise excellent reference. Use a shrinking
    # robust loss with a floor for imperfect PSFs and unknown confusion.
    sky = np.ma.median(np.ma.masked_where(~np.isfinite(err), data), axis=1).filled(0.0)
    confusion = np.median(abs(data - sky[:, None]), axis=1)
    noise = np.hypot(err, confusion[:, None])
    noise *= np.maximum(1.0, (np.hypot(dx, dy) / 2.0) ** 2)
    params = np.zeros((len(dx), 5))
    params[:, 0] = refs.power
    params[:, 1] = sky
    params[:, 4] = 0.7
    for iteration in range(7):
        amp, bg, sx, sy, sigma = params.T[..., None]
        gx, cx, wx = _axis(dx - sx, sigma)
        gy, cy, wy = _axis(dy - sy, sigma)
        model = gx * gy
        difference = data - bg - amp * model
        scale = np.maximum(np.hypot(noise, 0.06 * abs(amp) * model), 1e-20)
        robust = np.hypot(scale, difference / (5 if iteration < 2 else 2.5))
        residual = difference / robust
        design = np.stack(
            [model, np.ones_like(model), cx * gy, cy * gx, wx * gy + wy * gx], axis=2
        )
        design /= robust[..., None]
        t = np.swapaxes(design, 1, 2)
        normal = t @ design
        # A negligible diagonal protects singular, already-masked stamps.
        normal += (
            np.eye(5)
            * (np.trace(normal, axis1=1, axis2=2) + 1e-24)[:, None, None]
            * 1e-12
        )
        delta = np.linalg.solve(normal, (t @ residual[..., None]))[..., 0]
        delta[:, 2:] /= np.maximum(amp, refs.power[:, None] * 0.1)
        delta[:, 2:] = np.clip(delta[:, 2:], -0.2, 0.2)
        params += delta
        params[:, 4] = np.clip(params[:, 4], 0.3, 1.7)
    amp, bg, sx, sy, sigma = params.T
    valid &= (
        (sigma > 0.32)
        & (sigma < 1.6)
        & (amp > 0.6 * refs.power)
        & (amp < 2 * refs.power)
        & (np.hypot(sx, sy) < 0.45)
    )
    return params, valid, (dx - sx[:, None], dy - sy[:, None]), data


def _residual_grid(dx, dy, residual, os=4, radius=4):
    """Deposit PSF residuals with bilinear weights in a subpixel grid."""
    size = 2 * radius * os + 1
    keep = np.isfinite(residual) & (abs(dx) < radius) & (abs(dy) < radius)
    ix, iy = (dx[keep] + radius) * os, (dy[keep] + radius) * os
    residual = residual[keep]
    x0, y0 = np.floor(ix).astype(int), np.floor(iy).astype(int)
    sums = np.zeros((size, size))
    counts = np.zeros_like(sums)
    for i in (0, 1):
        for j in (0, 1):
            w = (1 - abs(ix - x0 - i)) * (1 - abs(iy - y0 - j))
            np.add.at(counts, (y0 + j, x0 + i), w)
            np.add.at(sums, (y0 + j, x0 + i), w * residual.ravel())
    return sums / np.maximum(counts, 1.0), counts


def _normalize_grid(samples, os=4):
    # Integrals at each of the os² integer-pixel phases must agree.
    grid = np.maximum(samples, 0.0)
    for i, j in np.ndindex(os, os):
        v = grid[j::os, i::os]
        v /= max(v.sum(), 1e-12)
    return grid


def calibrate_psf(frame, peaks: Peaks):
    """Infer a frame response from well-measured isolated stars where possible."""
    # PSF references require complete 7 x 7 stamp footprints after the
    # subpixel peak refinement. Retain all peaks for the isolation test.
    centers = np.floor(peaks.xy + 0.5)
    complete = np.all(
        (centers >= 3) & (centers < np.asarray(frame.data.shape[::-1]) - 3), axis=1
    )
    snr_ok = np.flatnonzero((peaks.snr >= 25) & complete)
    if len(snr_ok):
        distances, _ = cKDTree(peaks.xy).query(peaks.xy[snr_ok], k=2)
        isolated = snr_ok[distances[:, 1] > 4.5]
    else:
        isolated = snr_ok
    if len(isolated) < 3:
        return GaussianPSF(
            0.7,
            {"model": "assumed_gaussian", "sigma_px": 0.7, "references": len(isolated)},
        )
    idx = isolated[np.argsort(-peaks.snr[isolated], kind="stable")[:1024]]
    refs = peaks.subset(idx)
    params, valid, (dx, dy), data = _fit_isolated(frame, refs)
    if valid.sum() < 3:
        return GaussianPSF(
            0.7,
            {
                "model": "assumed_gaussian",
                "sigma_px": 0.7,
                "references": int(valid.sum()),
            },
        )
    sigma = float(np.median(params[valid, 4]))
    valid &= abs(params[:, 4] - sigma) < 0.16 * sigma
    evidence = {
        "model": "measured_gaussian",
        "sigma_px": sigma,
        "references": int(valid.sum()),
    }
    rich = valid & (refs.snr >= 60)
    if rich.sum() < 80:
        return GaussianPSF(sigma, evidence)
    stars = refs.xy[rich] + params[rich, 2:4]
    phases, _, _ = np.histogram2d(*(stars % 1.0).T, bins=4, range=((0, 1), (0, 1)))
    if (phases >= 2).sum() < 13:
        return GaussianPSF(sigma, evidence)
    dx, dy = dx[rich], dy[rich]
    normalized = (data[rich] - params[rich, 1:2]) / params[rich, 0:1]
    residual = normalized - gaussian(dx, dy, sigma)
    # Keep real, phase-dependent deviations; reject unrelated faint companions.
    residual = np.clip(residual, -0.08, 0.08)
    # Bad wings are never allowed to enter the empirical response.
    _, _, _, errors, _ = pixels(frame, refs.xy[rich], 3)
    good = np.isfinite(errors)
    residual[~good] = np.nan
    pooled, counts = _residual_grid(dx, dy, residual)
    # A second pass clips around the geometry-dependent response.
    pred = ndimage.map_coordinates(pooled, [(dy + 4) * 4, (dx + 4) * 4], order=1)
    threshold = np.maximum(0.003, 3.0 / refs.snr[rich, None])
    residual = pred + np.clip(residual - pred, -threshold, threshold)
    pooled, counts = _residual_grid(dx, dy, residual)
    gy, gx = np.mgrid[-16:17, -16:17] / 4
    base = gaussian(gx, gy, sigma)
    # Outer cells have incomplete coverage. Retain an analytic tail there.
    correction = pooled * np.minimum(counts / 8, 1)
    n = 3 if len(stars) >= 540 else 1
    edges_y = np.linspace(0, frame.data.shape[0], n + 1)
    edges_x = np.linspace(0, frame.data.shape[1], n + 1)
    samples = np.empty((n, n, 33, 33))
    for j, i in np.ndindex(n, n):
        selected = (
            (stars[:, 0] >= edges_x[i])
            & (stars[:, 0] < edges_x[i + 1])
            & (stars[:, 1] >= edges_y[j])
            & (stars[:, 1] < edges_y[j + 1])
        )
        local = correction
        if selected.sum() >= 45 and n > 1:
            grid, weight = _residual_grid(
                dx[selected], dy[selected], residual[selected]
            )
            local = (weight * grid + 5 * correction) / (weight + 5)
        samples[j, i] = _normalize_grid(base + local)
    return EffectivePSF(
        samples,
        (edges_x[1:] + edges_x[:-1]) / 2,
        (edges_y[1:] + edges_y[:-1]) / 2,
        4,
        {
            **evidence,
            "model": "empirical_epsf",
            "references": len(stars),
            "oversampling": 4,
            "normalization": "phase_sum",
            "field_nodes": [n, n],
        },
    )


def refine_centers(frame, positions, psf):
    """PSF-fit reference positions for registration, never moving a forced star."""
    if not len(positions):
        return positions.copy()
    x, y = positions.T
    dx, dy, data, err, _ = pixels(frame, positions, 2)
    offsets = np.zeros_like(positions)
    background = np.median(data, axis=1, keepdims=True)
    noise = np.hypot(err, np.median(abs(data - background), axis=1, keepdims=True))
    noise *= np.maximum(1.0, (np.hypot(dx, dy) / 1.6) ** 2)
    residual = np.zeros_like(data)
    for _ in range(3):
        rx, ry = dx - offsets[:, :1], dy - offsets[:, 1:]
        ps = psf.evaluate(rx, ry, x, y)
        h = 0.01
        cx = (psf.evaluate(rx - h, ry, x, y) - ps) / h
        cy = (psf.evaluate(rx, ry - h, x, y) - ps) / h
        design = np.stack((ps, np.ones_like(ps), cx, cy), axis=2)
        noise = np.hypot(noise, residual / 3)
        w = 1.0 / np.square(noise)
        t = np.swapaxes(design * w[..., None], 1, 2)
        normal = t @ design
        normal += (
            np.eye(4)
            * (np.trace(normal, axis1=1, axis2=2) + 1e-24)[:, None, None]
            * 1e-12
        )
        coef = np.linalg.solve(normal, t @ data[..., None])[..., 0]
        residual = data - (design @ coef[..., None])[..., 0]
        offsets += np.clip(coef[:, 2:] / np.maximum(coef[:, :1], 1e-20), -0.25, 0.25)
    good = (np.linalg.norm(offsets, axis=1) < 0.45) & (coef[:, 0] > 0)
    return positions + np.where(good[:, None], offsets, 0.0)


def refine_pairs(frame, positions, companions, psf):
    """Joint centroid step for two resolved peaks sharing the same wings.

    Use only while constructing the roster or finding additional neighbors.
    The measured target positions for photometry always remain forced.
    """
    center = (positions + companions) / 2
    dx, dy, data, err, _ = pixels(frame, center, 4)
    relative = np.stack((positions - center, companions - center), axis=1)
    start = relative.copy()
    resid = np.zeros_like(data)
    for _ in range(4):
        columns = [np.ones_like(dx), dx / 4, dy / 4]
        for j in range(2):
            fx, fy = (center + relative[:, j]).T
            ax, ay = dx - relative[:, j, 0, None], dy - relative[:, j, 1, None]
            model = psf.evaluate(ax, ay, fx, fy)
            columns.extend(
                [
                    model,
                    (psf.evaluate(ax - 0.01, ay, fx, fy) - model) / 0.01,
                    (psf.evaluate(ax, ay - 0.01, fx, fy) - model) / 0.01,
                ]
            )
        design = np.stack(columns, axis=2)
        transpose = np.swapaxes(design / (err**2 + (resid / 4) ** 2)[..., None], 1, 2)
        normal = transpose @ design
        normal += (
            np.eye(9)
            * (np.trace(normal, axis1=1, axis2=2) + 1e-24)[:, None, None]
            * 1e-12
        )
        params = np.linalg.solve(normal, transpose @ data[..., None])[..., 0]
        resid = data - (design @ params[..., None])[..., 0]
        for j in range(2):
            b = 3 + 3 * j
            step = params[:, b + 1 : b + 3] / np.maximum(params[:, b : b + 1], 1e-20)
            relative[:, j] += np.clip(step, -0.25, 0.25)
    stable = np.max(np.linalg.norm(relative - start, axis=2), axis=1) < 0.7
    stable &= np.linalg.norm(relative[:, 1] - relative[:, 0], axis=1) > 1.1
    stable &= (params[:, 3] > 0) & (params[:, 6] > 0)
    return np.where(stable[:, None], center + relative[:, 0], positions)
