"""Per-exposure Roman WFI catalog photometry.

MAST serves the L2 detector source catalog as a Level 4 product. Its label is
local to a single exposure. Associate by sky position, retaining a quality mask
and a row even for ambiguous or absent targets. Never join by row or label.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from enum import IntFlag
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from astropy.time import Time
from scipy.spatial import cKDTree

from .ingest_phase import fit_phase, log_phase
from .ingest_seeds import ComparisonFields
from .ingest_table import Cancel, IngestError, Progress, _limit, file_digest
from .models import LightCurve, Source
from .wfi import ExposureTiming

if TYPE_CHECKING:
    from .archive import Product


class CatalogQuality(IntFlag):
    """Local reasons for masking samples, independent of native DQ bits."""

    MISSING = 1
    AMBIGUOUS = 2
    PSF_FAILED = 4
    IMAGE_DQ = 8
    CENTROID_WARNING = 16
    BAD_FLUX_OR_ERROR = 32
    EXPOSURE_PROBLEM = 64
    NO_ZERO_POINT = 128


_CACHE_VERSION = "roman-detector-psf-2"
_MAX_DETECTIONS = 2_000_000
_REFERENCES = 384
_MIN_REFERENCES = 12
_FIELD_RADIUS_ARCSEC = 60.0
_ARCSEC = np.pi / (180 * 3600)
_FLAGS = ("warning_flags", "image_flags", "image_flags2", "psf_flags")
_REQUIRED = {
    "label",
    "ra_psf",
    "dec_psf",
    "x_psf",
    "y_psf",
    "psf_flux",
    "psf_flux_err",
    *_FLAGS,
}
_AUX = {
    "aper02_flux": "aperture_flux",
    "aper02_flux_err": "aperture_error",
    "psf_gof": "psf_gof",
    "psf_cfit": "psf_cfit",
    "is_extended": "is_extended",
    "nn_distance": "nn_arcsec",
    "aper_bkg_flux": "background",
}
_MEASUREMENTS = {
    "label": "label",
    "x_psf": "x_px",
    "y_psf": "y_px",
    "psf_flux": "raw_flux",
    "psf_flux_err": "raw_error",
    **{name: name for name in _FLAGS},
    **_AUX,
}
_OUTPUT = {
    *_MEASUREMENTS.values(),
    "quality",
    "separation_arcsec",
    "east_arcsec",
    "north_arcsec",
    "time",
}


@dataclass
class _Frame:
    summary: dict
    data: dict[str, np.ndarray]
    comparisons: np.ndarray


def _metadata(
    product: Product, raw: dict[bytes, bytes], names: set[str]
) -> tuple[ExposureTiming, dict]:
    def field(key: str) -> str:
        value = raw.get(("roman.meta." + key).encode(), b"")
        if len(value) > 512:
            raise IngestError(f"Oversized Roman metadata field {key}.")
        return value.decode("utf-8")

    identity = {
        "telescope": "ROMAN",
        "instrument.name": "WFI",
        "model_type": "ImageSourceCatalogModel",
        "product_type": "l2",
        "coordinates.reference_frame": "ICRS",
        "filename": product.filename,
        "observation.program": str(product.program),
        "observation.visit_id": product.visit_id,
        "instrument.detector": product.detector,
        "instrument.optical_element": product.band,
    }
    if product.calibration:
        identity["calibration_software_version"] = product.calibration
    if product.crds_context:
        identity["ref_file.crds.context"] = product.crds_context
    for key, expected in identity.items():
        if field(key) != expected:
            raise IngestError(
                f"Unexpected or inconsistent detector catalog metadata for {key}."
            )

    # Read the simple column declarations only. Never evaluate any object
    # constructors, including those in serialized Astropy table metadata.
    schema = raw.get(b"table_meta_yaml", b"").split(b"\nmeta:", 1)[0].decode("utf-8")
    units = dict(
        re.findall(
            r"^- \{name: (\w+), (?:unit: ([^,}]+), )?datatype: \w+",
            schema,
            flags=re.MULTILINE,
        )
    )
    for key, expected in (
        ("psf_flux", "nJy"),
        ("psf_flux_err", "nJy"),
        ("x_psf", "pix"),
        ("y_psf", "pix"),
        ("aper02_flux", "nJy"),
        ("aper02_flux_err", "nJy"),
        ("aper_bkg_flux", "nJy / arcsec2"),
        ("nn_distance", "arcsec"),
    ):
        if key in names and units.get(key) != expected:
            raise IngestError(
                f"Unknown or missing unit for {key}. Expected {expected}."
            )
    if any(units.get(key) not in ("", "deg") for key in ("ra_psf", "dec_psf")):
        raise IngestError("Invalid Roman sky-coordinate units.")

    engineering = field("exposure.engineering_quality")
    truncated = field("exposure.truncated")
    problem = field("exposure.data_problem")
    bad = (
        engineering != "OK"
        or product.engineering_quality not in ("", "OK")
        or truncated not in ("False", "F")
        or product.exposure_truncated is True
        or any(
            str(v).upper() not in ("", "?", "NONE", "FALSE", "NO", "F", "0")
            for v in (problem, product.exposure_data_problem)
        )
    )
    meta = product.timing_meta
    meta["exposure"]["engineering_quality"] = engineering
    try:
        timing = ExposureTiming.from_metadata(meta)
        for key in ("start", "end"):
            utc = Time(field(f"exposure.{key}_time"), format="isot", scale="utc")
            if abs(utc.mjd - timing.provenance[f"{key}_mjd_utc"]) * 86400 > 0.0015:
                raise IngestError("Detector catalog time differs from MAST.")
        seconds = float(field("exposure.effective_exposure_time"))
        if (
            not math.isfinite(seconds)
            or seconds <= 0
            or seconds > timing.provenance["elapsed_s"] + 0.002
            or abs(seconds - product.exposure_s) > 0.001
        ):
            raise IngestError("Inconsistent Roman effective exposure duration.")
    except ValueError as exc:
        raise IngestError(f"Invalid detector catalog timing. {exc}") from exc

    return timing, {
        "dataset": product.dataset,
        "uri": product.uri,
        "revision": product.revision,
        "program": product.program,
        "detector": product.detector,
        "band": product.band,
        "calibration": field("calibration_software_version"),
        "crds_context": field("ref_file.crds.context"),
        "flat": field("ref_file.flat"),
        "engineering_quality": engineering,
        "truncated": truncated,
        "data_problem": problem,
        "exposure_problem": bad,
        "exposure_s": seconds,
        "timing": timing.provenance,
    }


def _read_table(product: Product, path: Path) -> tuple[ExposureTiming, dict, dict]:
    import pyarrow as pa
    import pyarrow.parquet as pq

    try:
        if path.stat().st_size != product.size:
            raise IngestError("Detector catalog size differs from the product record.")
        with pq.ParquetFile(
            path,
            thrift_string_size_limit=16 * 1024**2,
            thrift_container_size_limit=100_000,
        ) as table:
            names = set(table.schema_arrow.names)
            if (
                not _REQUIRED <= names
                or len(names) != len(table.schema_arrow.names)
                or table.metadata.num_rows > _MAX_DETECTIONS
            ):
                raise IngestError("Unknown or oversized Roman detector catalog schema.")
            timing, summary = _metadata(product, table.metadata.metadata or {}, names)
            columns = sorted(_REQUIRED | (_AUX.keys() & names))
            for key in columns:
                dtype = table.schema_arrow.field(key).type
                if key == "label" or key in _FLAGS:
                    valid = pa.types.is_integer(dtype) and dtype.bit_width <= 32
                elif key == "is_extended":
                    valid = pa.types.is_boolean(dtype)
                else:
                    valid = pa.types.is_floating(dtype) and (
                        key not in ("ra_psf", "dec_psf") or dtype.bit_width == 64
                    )
                if not valid:
                    raise IngestError(f"Invalid Roman detector column type for {key}.")
            values = table.read(columns=columns, use_threads=False)
            data = {}
            for name, column in zip(columns, values.columns, strict=True):
                if column.null_count and (name in _FLAGS or name == "label"):
                    raise IngestError("Null catalog flags or labels.")
                data[name] = column.to_numpy(zero_copy_only=False)
        summary["sha256"] = file_digest(path)
    except (OSError, UnicodeError, pa.ArrowException) as exc:
        raise IngestError("Invalid or unreadable detector catalog.") from exc
    if np.any(data["label"] < 1) or np.unique(data["label"]).size != len(data["label"]):
        raise IngestError("Invalid or duplicate source segmentation labels.")
    for key in _FLAGS:
        # The catalog stores the unsigned pixel bit pattern as signed int32.
        data[key] = data[key].astype(np.uint32, copy=False)
    summary["detections"] = len(data["label"])
    return timing, summary, data


def _quality(data: dict, bad_exposure: bool, allow_recovered_jumps: bool) -> np.ndarray:
    result = np.zeros(len(data["label"]), dtype=np.uint32)
    if bad_exposure:
        result[:] = CatalogQuality.EXPOSURE_PROBLEM
    result[data["psf_flags"] != 0] |= int(CatalogQuality.PSF_FAILED)
    invalid_centroid = ~np.isfinite(data["x_psf"]) | ~np.isfinite(data["y_psf"])
    result[(data["warning_flags"] != 0) | invalid_centroid] |= int(
        CatalogQuality.CENTROID_WARNING
    )
    # image_flags ORs all DQ pixels in a segment. A recovered JUMP_DET may
    # occur in the ramp of an otherwise usable fit. Preserve it for review.
    allowed = 4 if allow_recovered_jumps else 0
    bad = (data["image_flags"] & np.uint32(0xFFFFFFFF ^ allowed)) != 0
    result[bad | (data["image_flags2"] != 0)] |= int(CatalogQuality.IMAGE_DQ)
    invalid = (
        ~np.isfinite(data["psf_flux"])
        | ~np.isfinite(data["psf_flux_err"])
        | (data["psf_flux_err"] <= 0)
    )
    result[invalid] |= int(CatalogQuality.BAD_FLUX_OR_ERROR)
    return result


def _vectors(ra: np.ndarray, dec: np.ndarray) -> np.ndarray:
    ra, dec = np.deg2rad(ra), np.deg2rad(dec)
    return np.column_stack(
        (np.cos(ra) * np.cos(dec), np.sin(ra) * np.cos(dec), np.sin(dec))
    )


def _basis(ra: np.ndarray, dec: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    ra, dec = np.deg2rad(ra), np.deg2rad(dec)
    east = np.column_stack((-np.sin(ra), np.cos(ra), np.zeros_like(ra)))
    north = np.column_stack(
        (-np.cos(ra) * np.sin(dec), -np.sin(ra) * np.sin(dec), np.cos(dec))
    )
    return east, north


def _targets(sources: Sequence[Source], epoch: float) -> tuple[np.ndarray, np.ndarray]:
    ra = np.array([s.ra_deg for s in sources], dtype=float)
    dec = np.array([s.dec_deg for s in sources], dtype=float)
    if not np.all(np.isfinite(ra) & np.isfinite(dec)):
        raise IngestError(
            "Detector matching requires sky coordinates for every source."
        )
    if any("pmra_masyr" in s.metadata or "pmdec_masyr" in s.metadata for s in sources):
        # Propagate tangent-plane proper motions using mu_alpha*cos(delta)
        # and mu_delta. This remains well-conditioned at the coordinate poles.
        delta = np.zeros((len(sources), 2))
        for i, source in enumerate(sources):
            meta = source.metadata
            if "pmra_masyr" in meta or "pmdec_masyr" in meta:
                try:
                    delta[i] = [float(meta["pmra_masyr"]), float(meta["pmdec_masyr"])]
                    delta[i] *= (epoch - float(meta["ref_epoch"])) * _ARCSEC / 1000
                except (KeyError, ValueError, TypeError) as exc:
                    raise IngestError(
                        "Incomplete proper motion or reference epoch."
                    ) from exc
        if not np.isfinite(delta).all():
            raise IngestError("Invalid proper motion.")
        east, north = _basis(ra, dec)
        v = _vectors(ra, dec) + east * delta[:, 0, None] + north * delta[:, 1, None]
        ra = np.rad2deg(np.arctan2(v[:, 1], v[:, 0])) % 360
        dec = np.rad2deg(np.arctan2(v[:, 2], np.hypot(v[:, 0], v[:, 1])))
    return ra, dec


class _SkyIndex:
    """One-to-one spherical matching. Reject *all* parties to an ambiguous association."""

    def __init__(self, data: dict):
        ra, dec = data["ra_psf"], data["dec_psf"]
        valid = (
            np.isfinite(ra)
            & np.isfinite(dec)
            & (ra >= 0)
            & (ra < 360)
            & (np.abs(dec) <= 90)
        )
        self.rows = np.flatnonzero(valid)
        self.xyz = _vectors(ra[valid], dec[valid])
        self.tree = cKDTree(self.xyz)

    def match(self, ra, dec, radius: float) -> tuple[np.ndarray, np.ndarray, dict]:
        vector = _vectors(ra, dec)
        chord = 2 * np.sin(0.5 * radius * _ARCSEC)
        # Test association multiplicity in both directions. Even a target
        # with two possible counterparts can spoil a neighbor's unique match.
        dist, indices = self.tree.query(vector, k=2, distance_upper_bound=chord)
        present = np.isfinite(dist[:, 0])
        selected = indices[present, 0]
        ambiguous = np.isfinite(dist[:, 1])
        if len(selected):
            competitors = cKDTree(vector).query_ball_point(
                self.xyz[selected], chord, return_length=True
            )
            ambiguous[present] |= competitors > 1
        valid = present & ~ambiguous
        quality = np.zeros(len(ra), dtype=np.uint32)
        quality[~present] = CatalogQuality.MISSING
        quality[ambiguous] = CatalogQuality.AMBIGUOUS
        chosen = indices[valid, 0]
        rows = self.rows[chosen]
        offsets = self.xyz[chosen] - vector[valid]
        east, north = _basis(ra[valid], dec[valid])
        return (
            rows,
            quality,
            {
                "separation_arcsec": 2 * np.arcsin(dist[valid, 0] / 2) / _ARCSEC,
                "east_arcsec": np.sum(offsets * east, axis=1) / _ARCSEC,
                "north_arcsec": np.sum(offsets * north, axis=1) / _ARCSEC,
            },
        )


def _candidates(
    data: dict, quality: np.ndarray, index: _SkyIndex, *, comparison=False
) -> np.ndarray:
    rows = index.rows
    x, y = data["x_psf"][rows], data["y_psf"][rows]
    usable = (
        (quality[rows] == 0)
        & (data["psf_flux"][rows] > 0)
        & (x >= 8)
        & (x < 4080)
        & (y >= 8)
        & (y < 4080)
    )
    if "is_extended" in data:
        usable &= data["is_extended"][rows] == 0
    if "nn_distance" in data:
        usable &= data["nn_distance"][rows] >= (0.75 if comparison else 0.35)
    rows = rows[usable]
    snr = data["psf_flux"][rows] / data["psf_flux_err"][rows]
    rows = rows[snr >= 10]
    snr = snr[snr >= 10]
    if comparison or not len(rows):
        return rows[np.argsort(-snr, kind="stable")]
    # At the bright end many stars will saturate after even a slight pointing
    # change. Near the detection limit selection on a single epoch biases flux.
    # Prefer good PSF fits from the interquartile range before either tail.
    flux = data["psf_flux"][rows]
    low, high = np.percentile(flux, [25, 75])
    outside = (flux < low) | (flux > high)
    fit = data["psf_gof"][rows] if "psf_gof" in data else np.zeros(len(rows))
    return rows[np.lexsort((-snr, fit, outside))]


def _automatic(product, data, quality, index, epoch, limit) -> list[Source]:
    result = []
    for row in _candidates(data, quality, index)[:limit]:
        label = int(data["label"][row])
        meta = {
            "reference_dataset": product.dataset,
            "reference_label": label,
            "ref_epoch": epoch,
        }
        if product.band == "F146":
            meta["f146_mag"] = 31.4 - 2.5 * math.log10(data["psf_flux"][row])
        result.append(
            Source(
                f"{product.dataset}:{label}",
                float(data["ra_psf"][row]),
                float(data["dec_psf"][row]),
                meta,
            )
        )
    if not result:
        raise IngestError(
            "No usable stellar targets in the reference exposure. Supply a sky roster."
        )
    return result


def _comparisons(data, quality, index, ra, dec, radius) -> np.ndarray:
    pool = _candidates(data, quality, index, comparison=True)
    xyz = _vectors(data["ra_psf"][pool], data["dec_psf"][pool])
    distance = cKDTree(_vectors(ra, dec)).query(xyz, k=1)[0]
    distant = pool[distance > max(1.0, 2 * radius) * _ARCSEC]
    # Sample the middle half of the S/N distribution to avoid both
    # near-saturated and threshold-selected comparison stars.
    skip = min(len(distant) // 4, max(0, len(distant) - _REFERENCES) // 2)
    if len(distant) > _REFERENCES:
        distant = distant[
            np.linspace(skip, len(distant) - skip - 1, _REFERENCES, dtype=int)
        ]
    return np.column_stack((data["ra_psf"][distant], data["dec_psf"][distant]))


def _aligned(
    product: Product,
    path: Path,
    sources: Sequence[Source],
    refs: np.ndarray | None,
    *,
    limit: int,
    radius: float,
    allow_recovered_jumps: bool,
) -> tuple[_Frame, Sequence[Source], np.ndarray]:
    timing, summary, data = _read_table(product, path)
    quality = _quality(data, summary["exposure_problem"], allow_recovered_jumps)
    index = _SkyIndex(data)
    epoch = 2000.0 + (timing.mid_mjd_utc - 51544.5) / 365.25
    if not sources:
        sources = _automatic(product, data, quality, index, epoch, limit)
    ra, dec = _targets(sources, epoch)
    rows, mask, offsets = index.match(ra, dec, radius)
    matched = mask == 0
    summary.update(
        matched=len(rows),
        missing=int((mask == int(CatalogQuality.MISSING)).sum()),
        ambiguous=int((mask == int(CatalogQuality.AMBIGUOUS)).sum()),
        median_offset_arcsec=float(np.median(offsets["separation_arcsec"]))
        if len(rows)
        else None,
    )
    mask[matched] |= quality[rows]
    summary["valid_before_calibration"] = int((mask == 0).sum())
    summary["barycentric"] = timing.has_barycentric_time
    aligned = {
        "quality": mask,
        "time": timing.bjd_tdb(ra, dec)
        if timing.has_barycentric_time
        else np.full(len(ra), timing.mid_mjd_utc),
    }
    for column, name in _MEASUREMENTS.items():
        integer = column in _FLAGS or column == "label"
        dtype = np.float64 if column in ("psf_flux", "psf_flux_err") else np.float32
        values = (
            np.zeros(len(ra), dtype=np.uint32)
            if integer
            else np.full(len(ra), np.nan, dtype=dtype)
        )
        if column in data:
            values[matched] = data[column][rows]
        aligned[name] = values
    for name, values in offsets.items():
        aligned[name] = np.full(len(ra), np.nan, dtype=np.float32)
        aligned[name][matched] = values

    if refs is None:
        refs = _comparisons(data, quality, index, ra, dec, radius)
    comparisons = np.full((len(refs), 4), np.nan, dtype=np.float32)
    if len(refs):
        r, flags, _ = index.match(*refs.T, radius)
        usable = (quality[r] == 0) & (data["psf_flux"][r] > 0) & ~np.isin(r, rows)
        good = np.flatnonzero(flags == 0)[usable]
        for j, column in enumerate(("psf_flux", "psf_flux_err", "x_psf", "y_psf")):
            comparisons[good, j] = data[column][r[usable]]
    return _Frame(summary, aligned, comparisons), sources, refs


def _digest(obj) -> str:
    return hashlib.sha256(
        json.dumps(
            obj,
            sort_keys=True,
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def _roster_key(sources: Sequence[Source]) -> str:
    if len({s.source_id for s in sources}) != len(sources):
        raise IngestError("Duplicate sky roster identifiers.")
    return _digest(
        [
            [
                s.source_id,
                s.ra_deg,
                s.dec_deg,
                *(
                    s.metadata.get(k)
                    for k in ("ref_epoch", "pmra_masyr", "pmdec_masyr")
                ),
            ]
            for s in sources
        ]
    )


def _checkpoint(
    path: Path,
    key: str,
    frame: _Frame,
    new_sources: Sequence[Source],
    new_refs: np.ndarray | None,
) -> None:
    # Store the raw aligned samples. Ensemble calibration must be recomputed
    # over the actual set of epochs on each run or refresh.
    header = {
        "key": key,
        "summary": frame.summary,
        "sources": [asdict(s) for s in new_sources],
    }
    info = json.dumps(header, allow_nan=False, separators=(",", ":")).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = tempfile.NamedTemporaryFile(
        dir=path.parent, suffix=".tmp", delete=False
    )
    try:
        with temporary:
            np.savez_compressed(
                temporary,
                header=np.frombuffer(info, np.uint8),
                **frame.data,
                comparisons=frame.comparisons,
                seed=new_refs if new_refs is not None else np.empty((0, 2)),
            )
        os.replace(temporary.name, path)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def _restore(
    path: Path,
    key: str,
    product: Product,
    sources: Sequence[Source],
    refs: np.ndarray | None,
    original: Path | None,
) -> tuple[_Frame, Sequence[Source], np.ndarray] | None:
    if not path.is_file():
        return None
    try:
        with np.load(path, allow_pickle=False) as values:
            header = json.loads(values["header"].tobytes())
            summary = header["summary"]
            if (
                header["key"] != key
                or summary["revision"] != product.revision
                or summary["dataset"] != product.dataset
            ):
                return None
            if (
                original is not None
                and original.is_file()
                and file_digest(original) != summary["sha256"]
            ):
                return None
            if not sources:
                sources = [Source(**item) for item in header["sources"]]
            if refs is None:
                refs = values["seed"]
            data = {name: values[name] for name in _OUTPUT}
            comparisons = values["comparisons"]
            if (
                not sources
                or any(
                    a.shape != (len(sources),) or a.dtype.kind not in "fu"
                    for a in data.values()
                )
                or refs.ndim != 2
                or refs.shape[1] != 2
                or len(refs) > _REFERENCES
                or not np.isfinite(refs).all()
                or np.any((refs[:, 0] < 0) | (refs[:, 0] >= 360))
                or np.any(np.abs(refs[:, 1]) > 90)
                or comparisons.shape != (len(refs), 4)
                or not np.isfinite(data["time"]).all()
                or data["quality"].dtype != np.uint32
            ):
                return None
            return _Frame(summary, data, comparisons), sources, refs
    except (
        OSError,
        KeyError,
        ValueError,
        TypeError,
        EOFError,
        zipfile.BadZipFile,
        zlib.error,
    ):
        # A damaged internal checkpoint is a miss. Revalidate the original.
        return None


def _median(values: np.ndarray, axis: int) -> np.ndarray:
    return np.ma.median(np.ma.masked_invalid(values), axis=axis).filled(np.nan)


def _zero_points(
    frames: list[_Frame], *, ensemble: bool, cancel: Cancel
) -> dict[str, np.ndarray]:
    """Median polish in log flux on disjoint stars, never on the targets."""
    n = len(frames)
    scales = np.ones(n)
    uncertainties = np.zeros(n)
    excess = np.zeros(n)
    counts = np.zeros(n, dtype=int)
    coefficients = np.zeros((n, 4))
    groups: dict[str, list[int]] = {}
    for i, frame in enumerate(frames):
        groups.setdefault(frame.summary["field_anchor"], []).append(i)
        frame.summary["ensemble_status"] = (
            "insufficient_comparisons" if ensemble else "disabled"
        )
    for indices in groups.values():
        rows = np.array(
            [
                i
                for i in indices
                if np.count_nonzero(np.isfinite(frames[i].comparisons[:, 0]))
                >= _MIN_REFERENCES
            ],
            dtype=int,
        )
        if not ensemble or len(rows) < 3:
            continue
        stars = np.stack([frames[i].comparisons for i in rows]).astype(float)
        good = np.isfinite(stars[:, :, 0])
        stable = good.sum(axis=0) >= max(3, math.ceil(0.5 * len(rows)))
        if stable.sum() < _MIN_REFERENCES:
            continue
        flux, error = stars[:, stable, 0], stars[:, stable, 1]
        measured = np.log(flux)
        relative = error / flux
        # Separate the per-star intercepts from the common zero point.
        offsets = np.zeros(len(rows))
        enough = np.isfinite(measured).sum(axis=1) >= _MIN_REFERENCES
        if enough.sum() < 3:
            continue
        for _ in range(3):
            baseline = _median(measured[enough] - offsets[enough, None], 0)
            residual = measured - baseline
            offsets = _median(residual, 1)
            offsets -= np.nanmedian(offsets[enough])
        # Test subpixel response against disjoint held-out stars. Keep a
        # correction only if this effect is reproducible across exposures.
        fits = {}
        if enough.sum() >= 5:
            for j in np.flatnonzero(enough):
                if cancel and j % 64 == 0:
                    cancel()
                fit = fit_phase(stars[j, stable, 2], stars[j, stable, 3], residual[j])
                if fit is not None:
                    fits[j] = fit
        if len(fits) < 3:
            fits.clear()
        for j, (coef, _, ratio) in fits.items():
            coefficients[rows[j]] = coef
            frames[rows[j]].summary["phase_validation_ratio"] = ratio
            residual[j] -= log_phase(stars[j, stable, 2], stars[j, stable, 3], coef)
        center = _median(residual, 1)
        offsets = center - np.nanmedian(center[enough])
        scatter = 1.4826 * _median(np.abs(residual - center[:, None]), 1)
        for j, (_, held_out, _) in fits.items():
            scatter[j] = max(scatter[j], held_out)
        shot = _median(relative, 1)
        nref = np.sum(np.isfinite(residual), axis=1)
        good_frame = (nref >= _MIN_REFERENCES) & np.isfinite(offsets + scatter + shot)
        if good_frame.sum() < 3:
            coefficients[rows] = 0
            continue
        coefficients[rows[~good_frame]] = 0
        accepted = rows[good_frame]
        scales[accepted] = np.exp(offsets[good_frame])
        counts[accepted] = nref[good_frame]
        # Approximate sampling error of a median and independent-star
        # excess scatter above formal noise. Keep both terms separately.
        uncertainties[accepted] = (
            scales[accepted]
            * np.sqrt(np.pi / 2 + 4 * np.any(coefficients[accepted], axis=1))
            * np.maximum(scatter[good_frame], shot[good_frame])
            / np.sqrt(counts[accepted])
        )
        excess[accepted] = np.sqrt(
            np.maximum(0, scatter[good_frame] ** 2 - shot[good_frame] ** 2)
        )
        for i in indices:
            if counts[i] == 0:
                frames[i].data["quality"] |= int(CatalogQuality.NO_ZERO_POINT)
                frames[i].summary["ensemble_status"] = "masked_no_zero_point"
            else:
                frames[i].summary["ensemble_status"] = "corrected"
    for i, frame in enumerate(frames):
        quality = frame.data["quality"]
        frame.summary.update(
            quality_counts={
                bit.name: int(np.count_nonzero(quality & int(bit)))
                for bit in CatalogQuality
            },
            ensemble_scale=float(scales[i]),
            ensemble_scale_error=float(uncertainties[i]),
            ensemble_excess_scatter=float(excess[i]),
            ensemble_references=int(counts[i]),
            phase_coefficients=coefficients[i].tolist(),
            usable=int((frame.data["quality"] == 0).sum()),
        )
    return {
        "ensemble_scale": scales,
        "ensemble_scale_error": uncertainties,
        "ensemble_excess_scatter": excess,
        "ensemble_references": counts,
    }


def _curves(
    frames: list[_Frame],
    sources: Sequence[Source],
    *,
    audit: dict,
    radius: float,
    ensemble: bool,
    allow_recovered_jumps: bool,
    cancel: Cancel,
) -> list[LightCurve]:
    frames.sort(key=lambda f: f.summary["timing"]["mid_mjd_utc"])
    info = [f.summary for f in frames]
    times = np.array([s["timing"]["mid_mjd_utc"] for s in info])
    band = np.array([s["band"] for s in info])
    seconds = np.array([s["exposure_s"] for s in info])
    ids = np.array([s["dataset"] for s in info])
    shared = _zero_points(frames, ensemble=ensemble, cancel=cancel)
    shared["mjd_utc"] = times
    shared["detector"] = np.array([int(s["detector"][3:]) for s in info])
    bjd = all(s["barycentric"] for s in info)
    states = [s["timing"]["ephemeris"] for s in info]
    if bjd:
        for i, axis in enumerate("xyz"):
            shared[f"observer_{axis}_km"] = np.array(
                [
                    state["position_km"][i]
                    + state["velocity_km_s"][i] * state["propagation_s"]
                    for state in states
                ]
            )
    time_system = "BJD_TDB" if bjd else "MJD_UTC"
    manifest = _digest([(s["revision"], s["sha256"]) for s in info])
    calibrated = int(np.count_nonzero(shared["ensemble_references"]))
    phase = np.array([s["phase_coefficients"] for s in info])
    phase_count = int(np.any(phase, axis=1).sum())
    warnings = [
        "Exposure interval midpoints do not include per-pixel readout corrections."
    ]
    if not bjd:
        warnings.append(
            "Missing or invalid Roman ephemeris. All epochs use uncorrected MJD UTC."
        )
    if any(s and s["type"] == "PREDICTED" for s in states):
        warnings.append(
            "Predicted spacecraft ephemeris. Recheck with the definitive orbit."
        )
    if any(s["data_problem"] in ("", "?") for s in info):
        warnings.append(
            "The exposure data-problem flag is unset or unknown for some epochs."
        )
    if calibrated < len(info):
        warnings.append(
            "Some frames lack an independent ensemble correction. Inspect ensemble_references."
        )
    fields = {s["field_anchor"] for s in info}
    covered = {s["field_anchor"] for s in info if s["matched"]}
    if covered != fields:
        warnings.append(
            "Some detector pointings have no matched targets. Check the roster and sky coverage."
        )
    contexts = sorted({s["crds_context"] for s in info})
    if len(contexts) != 1:
        warnings.append(
            "Mixed calibration contexts. Check for offsets between releases."
        )
    if "roman_0104.pmap" in contexts:
        warnings.append(
            "Commissioning ice-flat calibration can leave time-dependent photometric offsets."
        )
    meta = {
        "origin": "roman_detector_catalog",
        "photometry": "psf_flux",
        "flux_unit": "nJy",
        "manifest_sha256": manifest,
        "roster_astrometry_sha256": audit["roster_astrometry_sha256"],
        "comparison_fields_sha256": _digest(
            sorted(f["sha256"] for f in audit["comparison_fields"])
        ),
        "extraction_version": _CACHE_VERSION,
        "max_separation_arcsec": radius,
        "crds_contexts": contexts,
        "calibration_versions": sorted({s["calibration"] for s in info}),
        "ephemeris_types": sorted({s["type"] for s in states if s}),
        "quality_bits": {q.name: int(q) for q in CatalogQuality},
        "allow_recovered_jumps": allow_recovered_jumps,
        "ensemble": ensemble,
        "corrected_exposures": calibrated,
        "phase_corrected_exposures": phase_count,
        "warnings": warnings,
    }
    audit.update(
        frames=info,
        field_radius_arcsec=_FIELD_RADIUS_ARCSEC,
        fields=len(fields),
        fields_with_targets=len(covered),
        quality_counts={
            q.name: sum(s["quality_counts"][q.name] for s in info)
            for q in CatalogQuality
        },
        sources=len(sources),
        exposures=len(frames),
        time_system=time_system,
        rows=len(sources) * len(frames),
        **meta,
        **{
            name: sum(s[name] for s in info)
            for name in ("matched", "missing", "ambiguous", "usable")
        },
    )
    # Consume frame arrays one column at a time, avoiding an additional full
    # copy of a many-epoch observation grid in memory.
    columns = {
        name: np.stack([frame.data.pop(name) for frame in frames], axis=1)
        for name in _OUTPUT
    }
    quality = columns.pop("quality")
    timestamps = columns.pop("time")
    zero_point = shared.pop("ensemble_scale")
    zero_point_error = shared.pop("ensemble_scale_error")
    relative = np.hypot(
        zero_point_error / zero_point, shared["ensemble_excess_scatter"]
    )
    curves = []
    for i, source in enumerate(sources):
        if i % 64 == 0 and cancel:
            cancel()
        aux = {name: values[i] for name, values in columns.items()}
        phase_scale = np.ones(len(frames))
        if phase_count:
            evaluated = log_phase(aux["x_px"], aux["y_px"], phase)
            phase_scale = np.exp(np.where(np.isfinite(evaluated), evaluated, 0.0))
        scales = zero_point * phase_scale
        aux.update(
            pixel_phase_scale=phase_scale,
            ensemble_scale=scales,
            ensemble_scale_error=zero_point_error * phase_scale,
        )
        flux = aux["raw_flux"] / scales
        error = np.hypot(aux["raw_error"] / scales, relative * flux)
        curves.append(
            LightCurve(
                source=source,
                time=timestamps[i] if bjd else times,
                flux=flux,
                error=error,
                band=band,
                exposure_s=seconds,
                quality=quality[i],
                time_system=time_system,
                metadata=dict(meta),
                exposure_id=ids,
                extras={**shared, **aux},
            )
        )
    return curves


def catalog_curves(
    products: Sequence[Product | tuple[Product, Path]],
    sources: Sequence[Source] = (),
    *,
    limit: int = 1000,
    max_separation_arcsec: float = 0.08,
    ensemble: bool = True,
    allow_recovered_jumps: bool = True,
    load_product: Callable[[Product], Path] | None = None,
    release_product: Callable[[Product, Path], None] | None = None,
    cache_dir: str | Path | None = None,
    comparison_fields: Sequence[dict] | None = None,
    cancel: Cancel = None,
    progress: Progress = None,
    audit: dict | None = None,
) -> list[LightCurve]:
    """Extract and calibrate a time series using one detector product at a time.

    Each item is either a (Product, local Path) pair, or a Product requiring
    load_product. For the latter, release_product runs even if processing fails.
    A private cache_dir permits retries without downloading validated products
    again. On a cache hit neither callback is invoked. For exact reconstruction
    without the earlier window, pass comparison_fields from the original audit.
    """
    limit = _limit(limit, 1000, "limit")
    if len(sources) > limit:
        raise IngestError(f"Source count exceeds the limit of {limit}.")
    if (
        type(max_separation_arcsec) not in (float, int)
        or not 0 < max_separation_arcsec <= 1
    ):
        raise IngestError(
            "The match radius must be positive and at most one arcsecond."
        )
    if type(ensemble) is not bool or type(allow_recovered_jumps) is not bool:
        raise IngestError("Invalid catalog quality configuration.")
    audit = {} if audit is None else audit
    audit.update(complete=False, cache_hits=0, duplicate_products=0)
    frames = []
    fields = ComparisonFields(
        cache_dir,
        products,
        replay=comparison_fields,
        config={
            "algorithm": _CACHE_VERSION,
            "registry_version": 1,
            "max_separation_arcsec": max_separation_arcsec,
            "field_radius_arcsec": _FIELD_RADIUS_ARCSEC,
            "allow_recovered_jumps": allow_recovered_jumps,
            "ensemble": ensemble,
            "min_references": _MIN_REFERENCES,
            "max_references": _REFERENCES,
        },
    )
    seen = {}
    roster = _roster_key(sources) if sources else None
    if sources:
        _targets(sources, 2000.0)
    for index, item in enumerate(products):
        if cancel:
            cancel()
        if isinstance(item, tuple):
            product, local = item
            local = Path(local)
        else:
            product, local = item, None
        if product.kind != "catalog":
            raise IngestError("Expected individual WFI detector catalogs.")
        if product.dataset in seen:
            prior_revision, prior_sha = seen[product.dataset]
            if product.revision != prior_revision:
                raise IngestError(
                    "Conflicting revisions of the same detector exposure."
                )
            if local is not None and file_digest(local) != prior_sha:
                raise IngestError("Conflicting bytes for the same detector exposure.")
            audit["duplicate_products"] += 1
            continue
        if progress:
            progress(f"Matching detector catalog {index + 1:,} of {len(products):,}")
        first = not sources
        field = None if first else fields.match(product, roster)
        refs = None if first or product.revision in field.unseeded else field.references
        if not ensemble:
            refs = np.empty((0, 2))
        seed = refs is None
        checkpoint = None
        loaded = None
        if cache_dir is not None:
            key_parts = [
                _CACHE_VERSION,
                product.revision,
                max_separation_arcsec,
                allow_recovered_jumps,
                ensemble,
                None if seed else hashlib.sha256(refs.tobytes()).hexdigest(),
            ]
            key = _digest([*key_parts, roster if roster else {"detect": limit}])
            checkpoint = Path(cache_dir) / key[:2] / f"{key}.npz"
            loaded = _restore(checkpoint, key, product, sources, refs, local)
        if loaded is not None:
            frame, sources, refs = loaded
            audit["cache_hits"] += 1
        else:
            if local is None and load_product is None:
                raise IngestError(
                    "A catalog requires a local path or a load_product callback."
                )
            path = local if local is not None else Path(load_product(product))
            try:
                frame, sources, refs = _aligned(
                    product,
                    path,
                    sources,
                    refs,
                    limit=limit,
                    radius=max_separation_arcsec,
                    allow_recovered_jumps=allow_recovered_jumps,
                )
                if checkpoint is not None:
                    _checkpoint(
                        checkpoint,
                        key,
                        frame,
                        sources if first else (),
                        refs if seed else None,
                    )
            finally:
                if local is None and release_product is not None:
                    release_product(product, path)
        if first:
            roster = _roster_key(sources)
            field = fields.match(product, roster)
        fields.register(field, product, frame.summary["sha256"], refs)
        if checkpoint is not None and (first or seed):
            # A new field starts without a reference list. Its first aligned
            # exposure must also be addressable by the now-frozen positions,
            # including after an automatic target list becomes explicit.
            if seed and len(refs) >= _MIN_REFERENCES:
                key_parts[-1] = hashlib.sha256(refs.tobytes()).hexdigest()
            explicit = _digest([*key_parts, roster])
            alias = Path(cache_dir) / explicit[:2] / f"{explicit}.npz"
            if explicit != key and (not alias.is_file() or loaded is None):
                _checkpoint(
                    alias, explicit, frame, (), refs if key_parts[-1] is None else None
                )
        seen[product.dataset] = (product.revision, frame.summary["sha256"])
        frame.summary["field_anchor"] = field.anchor["dataset"]
        frames.append(frame)
        if cancel:
            cancel()
    if not frames:
        raise IngestError("No detector catalogs supplied.")
    if progress:
        progress(
            f"Calibrating {len(sources):,} sources across {len(frames):,} exposures"
        )
    audit.update(fields.audit(), roster_astrometry_sha256=roster)
    curves = _curves(
        frames,
        sources,
        audit=audit,
        radius=max_separation_arcsec,
        ensemble=ensemble,
        allow_recovered_jumps=allow_recovered_jumps,
        cancel=cancel,
    )
    audit["complete"] = True
    return curves
