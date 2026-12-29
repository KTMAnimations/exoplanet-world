"""Validated Roman WFI Level 2 rate images, native GWCS and exposure timing."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from astropy.coordinates import ICRS, SkyCoord

from .wfi_timing import ExposureTiming, FrameError, _number, _sky

if TYPE_CHECKING:
    from .archive import Product

__all__ = ["ExposureTiming", "FrameError", "RomanFrame", "read_frame"]

_FILTERS = {"F062", "F087", "F106", "F129", "F146", "F158", "F184", "F213"}
_DETECTORS = {f"WFI{i:02d}" for i in range(1, 19)}
_RATE_STEPS = (
    "dq_init",
    "saturation",
    "refpix",
    "linearity",
    "dark",
    "ramp_fit",
    "assign_wcs",
    "flat_field",
)


def _section(parent: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    section = parent.get(name)
    if not isinstance(section, Mapping):
        raise FrameError(f"Missing or malformed Roman {name}")
    return section


def _scalars(
    meta: Mapping[str, Any], name: str, keys: tuple[str, ...]
) -> dict[str, Any]:
    """Copy selected, small metadata values out of the ASDF tree."""
    section = meta.get(name) or {}
    result = {}
    for key in keys:
        value = section.get(key)
        if isinstance(value, np.generic):
            value = value.item()
        if isinstance(value, (str, int, bool)) or (
            isinstance(value, float) and np.isfinite(value)
        ):
            result[key] = value
    return result


def _calibration(
    meta: Mapping[str, Any], warnings: list[str]
) -> tuple[str, dict[str, Any]]:
    steps = _section(meta, "cal_step")
    incomplete = [name for name in _RATE_STEPS if steps.get(name) != "COMPLETE"]
    if incomplete:
        raise FrameError("Incomplete L2 calibration steps " + ", ".join(incomplete))
    if steps.get("tweakreg") != "COMPLETE":
        warnings.append(
            "Astrometric refinement did not complete. Check alignment against field stars."
        )
    # photom populates metadata. Only flux applies the scale to the pixels.
    flux_step = steps.get("flux")
    if flux_step == "COMPLETE":
        unit = "MJy/sr"
    elif flux_step in ("INCOMPLETE", "SKIPPED", "N/A"):
        unit = "DN/s"
    else:
        raise FrameError("Missing or ambiguous L2 flux calibration status")
    photometry = _scalars(
        meta,
        "photometry",
        (
            "conversion_megajanskys",
            "conversion_megajanskys_uncertainty",
            "pixel_area",
        ),
    )
    factor = photometry.get("conversion_megajanskys")
    if (
        steps.get("photom") != "COMPLETE"
        or factor is None
        or _number(factor, "photometric scale") <= 0
    ):
        if unit == "MJy/sr":
            raise FrameError(
                "Missing photometric calibration for a flux-scaled exposure"
            )
        warnings.append(
            "Photometric conversion unavailable. Use relative count rates only."
        )
    references = meta.get("ref_file") or {}
    context = (references.get("crds") or {}).get("context")
    if context == "roman_0104.pmap":
        warnings.append(
            "CRDS roman_0104.pmap ice-flat normalization can produce time-dependent flux offsets."
        )
    if not context:
        warnings.append("No CRDS calibration context recorded.")
    return unit, {
        "unit": unit,
        "cal_step": {str(k): str(v) for k, v in steps.items()},
        "calibration_software_version": str(
            meta.get("calibration_software_version") or ""
        ),
        "crds_context": str(context) if context else None,
        "references": {
            str(k): str(v) for k, v in references.items() if isinstance(v, str)
        },
        "photometry": photometry,
    }


def _validate_wcs(meta: Mapping[str, Any], shape: tuple[int, int]) -> dict[str, Any]:
    from gwcs import WCS

    wcs = meta.get("wcs")
    if (
        not isinstance(wcs, WCS)
        or not isinstance(wcs.output_frame.reference_frame, ICRS)
        or tuple(wcs.world_axis_units) != ("deg", "deg")
        or tuple(wcs.world_axis_physical_types) != ("pos.eq.ra", "pos.eq.dec")
        or _section(meta, "coordinates").get("reference_frame") != "ICRS"
    ):
        raise FrameError("Missing or incompatible Roman ICRS GWCS")
    height, width = shape
    if wcs.bounding_box is not None:
        bounds = wcs.bounding_box.bounding_box(order="F")
        expected = ((-0.5, width - 0.5), (-0.5, height - 0.5))
        if not np.allclose(bounds, expected, rtol=0, atol=1e-6):
            raise FrameError("GWCS bounding box does not match science pixels")
    x, y = np.meshgrid(np.linspace(0, width - 1, 3), np.linspace(0, height - 1, 3))
    x, y = x.ravel(), y.ravel()
    ra, dec = wcs.pixel_to_world_values(x, y)
    _sky(ra, dec)
    xp, yp = wcs.world_to_pixel_values(ra, dec)
    residual = float(np.max(np.hypot(xp - x, yp - y)))
    if not np.isfinite(residual) or residual > 0.25:
        raise FrameError("GWCS fails the detector round-trip test")
    # A self-consistent transform can still have the wrong plate scale.
    cx, cy = (width - 1) / 2, (height - 1) / 2
    center = SkyCoord(
        *wcs.pixel_to_world_values(
            np.array([cx, cx + 0.5, cx]),
            np.array([cy, cy, cy + 0.5]),
        ),
        unit="deg",
    )
    scales = center[0].separation(center[1:]).arcsec * 2
    if not np.all((0.08 <= scales) & (scales <= 0.15)):
        raise FrameError("Unexpected WFI GWCS plate scale")
    return {
        "name": str(wcs.name or ""),
        "arcsec_per_pixel_xy": scales.tolist(),
        "frame": "ICRS",
        "origin": 0,
        "max_native_roundtrip_px": residual,
        "fit": _scalars(
            meta, "wcs_fit_results", ("nmatches", "rmse", "mae", "fitgeom", "status")
        ),
    }


def _plane(
    root: Mapping[str, Any], key: str, shape: tuple[int, int] | None = None
) -> Any:
    array = root.get(key)
    # Roman archive products are self-contained, with local ASDF blocks.
    if isinstance(getattr(array, "_source", None), str):
        raise FrameError(f"External ASDF block for {key}")
    if array is None or not hasattr(array, "shape"):
        raise FrameError(f"Missing Roman {key} plane")
    if getattr(array, "_mask", None) is not None:
        raise FrameError(f"Unexpected separate mask for {key}")
    if len(array.shape) != 2 or min(array.shape) < 2 or max(array.shape) > 4088:
        raise FrameError(f"Invalid WFI {key} shape")
    if shape is not None and array.shape != shape:
        raise FrameError(f"WFI {key} shape does not match science data")
    dtype = array.dtype
    if key.startswith("dq"):
        valid = dtype.kind == "u" and dtype.itemsize == 4
    else:
        valid = dtype.kind == "f" and dtype.itemsize in (
            (2, 4) if key in ("err", "dumo") else (4,)
        )
    if not valid:
        raise FrameError(f"Invalid WFI {key} dtype")
    return array


def _pixels(
    root: Mapping[str, Any],
    shape: tuple[int, int],
    allow_recovered_jumps: bool,
    allow_partial_ramps: bool,
    use_uniform_ramps: bool,
) -> tuple:
    from roman_datamodels.dqflags import pixel

    err_block = _plane(root, "err", shape)
    dq_block = _plane(root, "dq", shape)
    dq2_block = _plane(root, "dq2", shape) if "dq2" in root else None
    dumo = np.asarray(_plane(root, "dumo", shape)) if use_uniform_ramps else None
    data = np.asarray(root["data"], dtype=np.float32)
    if dumo is not None:
        # DUMO is the signed uniform-minus-optimal difference, including
        # legitimate zero offsets. Preserve invalid science rates as invalid
        # even when the archive happens to provide a finite DUMO there.
        with np.errstate(invalid="ignore", over="ignore"):
            data = np.add(data, dumo, dtype=np.float32)
    err = np.asarray(err_block, dtype=np.float32)
    dq = np.asarray(dq_block, dtype=np.uint32)
    dq2 = np.asarray(dq2_block) if dq2_block is not None else None
    allowed = int(pixel.JUMP_DET) if allow_recovered_jumps or allow_partial_ramps else 0
    if allow_partial_ramps:
        allowed |= int(pixel.SATURATED)
    veto = np.uint32(0xFFFFFFFF ^ allowed)
    flags = (pixel.DO_NOT_USE, pixel.SATURATED, pixel.JUMP_DET, pixel.GW_AFFECTED_DATA)
    counts = {flag.name: 0 for flag in flags}
    usable = np.empty(shape, dtype=bool)
    invalid_samples = retained_flagged = 0
    dumo_nonfinite = dumo_usable_zero = 0
    # Bound temporary bit masks and count arrays, including on a full detector.
    for first in range(0, shape[0], 256):
        rows = slice(first, first + 256)
        primary = dq[rows]
        good = usable[rows]
        np.isfinite(data[rows], out=good)
        good &= np.isfinite(err[rows])
        good &= err[rows] > 0
        invalid_samples += int(good.size - np.count_nonzero(good))
        good &= (primary & veto) == 0 if allowed else primary == 0
        if dq2 is not None:
            good &= dq2[rows] == 0
        if dumo is not None:
            dumo_nonfinite += int(good.size - np.count_nonzero(np.isfinite(dumo[rows])))
            dumo_usable_zero += int(np.count_nonzero(good & (dumo[rows] == 0)))
        if allowed:
            retained_flagged += int(np.count_nonzero(good & (primary != 0)))
        for flag in flags:
            counts[flag.name] += int(np.count_nonzero(primary & flag.value))
    count = int(np.count_nonzero(usable))
    if not count:
        if use_uniform_ramps:
            raise FrameError("WFI image has no usable uniform rates from data + dumo")
        raise FrameError("WFI image has no usable science pixels")
    quality = {
        "allow_recovered_jumps": allow_recovered_jumps or allow_partial_ramps,
        "allow_partial_ramps": allow_partial_ramps,
        "use_uniform_ramps": use_uniform_ramps,
        "retained_flagged_pixels": retained_flagged,
        "dq_nonzero": int(np.count_nonzero(dq)),
        "dq2_nonzero": int(np.count_nonzero(dq2)) if dq2 is not None else None,
        "dq_bits": counts,
        "invalid_data_or_error": invalid_samples,
        "usable_pixels": count,
        "usable_fraction": count / usable.size,
    }
    if dumo is not None:
        quality.update(
            dumo_dtype=str(dumo.dtype),
            dumo_nonfinite_pixels=dumo_nonfinite,
            dumo_usable_zero_pixels=dumo_usable_zero,
        )
    return data, err, dq, usable, quality


def _pair(a: np.ndarray, b: np.ndarray) -> tuple:
    if np.ndim(a) == 0:
        return float(a), float(b)
    return a, b


@dataclass(frozen=True, slots=True, eq=False)
class RomanFrame:
    """Arrays use [y, x]. GWCS methods use zero-based (x, y) and ICRS degrees."""

    data: np.ndarray = field(repr=False)
    err: np.ndarray = field(repr=False)
    dq: np.ndarray = field(repr=False)
    usable: np.ndarray = field(repr=False)
    detector: str
    filter: str
    unit: str
    exposure_s: float
    timing: ExposureTiming
    provenance: dict[str, Any] = field(repr=False)
    _wcs: Any = field(repr=False)

    @property
    def mid_mjd_utc(self) -> float:
        return self.timing.mid_mjd_utc

    @property
    def has_barycentric_time(self) -> bool:
        return self.timing.has_barycentric_time

    def bjd_tdb(self, ra_deg: Any, dec_deg: Any) -> np.ndarray | float:
        return self.timing.bjd_tdb(ra_deg, dec_deg)

    def pixel_to_world(self, x: Any, y: Any) -> tuple:
        x, y = np.broadcast_arrays(
            np.asarray(x, dtype=float), np.asarray(y, dtype=float)
        )
        if not x.size:
            return x.copy(), y.copy()
        ra, dec = self._wcs.pixel_to_world_values(x, y)
        return _pair(np.asarray(ra), np.asarray(dec))

    def world_to_pixel(self, ra_deg: Any, dec_deg: Any) -> tuple:
        ra, dec = _sky(ra_deg, dec_deg)
        if not ra.size:
            return ra.copy(), dec.copy()
        x, y = map(np.asarray, self._wcs.world_to_pixel_values(ra, dec))
        height, width = self.data.shape
        inside = (x >= -0.5) & (x <= width - 0.5) & (y >= -0.5) & (y <= height - 0.5)
        xx, yy = np.full(x.shape, np.nan), np.full(y.shape, np.nan)
        if np.any(inside):
            # GWCS provides an approximate inverse distortion polynomial. Remove
            # its small local bias by one forward/inverse fixed-point correction.
            ix, iy = x[inside], y[inside]
            replay = self._wcs.pixel_to_world_values(ix, iy)
            xp, yp = self._wcs.world_to_pixel_values(*replay)
            reliable = np.hypot(xp - ix, yp - iy) <= 0.25
            xx[inside] = np.where(reliable, ix + (ix - xp), np.nan)
            yy[inside] = np.where(reliable, iy + (iy - yp), np.nan)
        return _pair(xx, yy)

    def validate_product(self, product: Product) -> None:
        """Reject an image that does not match the archived detector exposure."""
        prov = self.provenance
        observation = prov["observation"]
        if (
            product.kind != "image"
            or self.detector != product.detector
            or self.filter != product.band
            or prov["filename"] != product.filename
            or prov["size_bytes"] != product.size
            or observation.get("program") != product.program
            or observation.get("visit_id") != product.visit_id
        ):
            raise FrameError("L2 identity differs from the MAST image product")
        if (
            product.calibration
            and prov["calibration_software_version"] != product.calibration
        ) or (product.crds_context and prov["crds_context"] != product.crds_context):
            raise FrameError("L2 calibration differs from the MAST image product")
        if (
            product.engineering_quality not in ("", "OK")
            or product.exposure_truncated
            or product.exposure_data_problem.upper()
            not in ("", "?", "NONE", "N/A", "FALSE", "NO", "F", "0")
        ):
            raise FrameError("MAST reports a problem with this exposure")
        archive = ExposureTiming.from_metadata(product.timing_meta)
        if abs(product.exposure_s - self.exposure_s) > 0.001 or any(
            abs(self.timing.provenance[k] - archive.provenance[k]) * 86400 > 0.0015
            for k in ("start_mjd_utc", "end_mjd_utc")
        ):
            raise FrameError("L2 exposure timing differs from MAST")
        if product.ephemeris:
            expected = archive.provenance["ephemeris"]
            actual = self.timing.provenance["ephemeris"]
            if bool(expected) != bool(actual) or (
                expected
                and (
                    expected["type"] != actual["type"]
                    or not np.allclose(
                        expected["midpoint_position_km"],
                        actual["midpoint_position_km"],
                        rtol=0,
                        atol=1.0,
                    )
                    or not np.allclose(
                        expected["velocity_km_s"],
                        actual["velocity_km_s"],
                        rtol=0,
                        atol=1e-4,
                    )
                )
            ):
                raise FrameError("L2 spacecraft ephemeris differs from MAST")

    def close(self) -> None:
        """No file descriptor is retained. Arrays live as long as their owners."""

    def __enter__(self) -> RomanFrame:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


def _decode(
    root: Mapping[str, Any],
    allow_recovered_jumps: bool,
    allow_partial_ramps: bool,
    use_uniform_ramps: bool,
) -> RomanFrame:
    meta = _section(root, "meta")
    instrument = _section(meta, "instrument")
    exposure = _section(meta, "exposure")
    if (
        meta.get("telescope") != "ROMAN"
        or meta.get("model_type") != "ImageModel"
        or meta.get("product_type") != "l2"
        or instrument.get("name") != "WFI"
        or exposure.get("type") != "WFI_IMAGE"
    ):
        raise FrameError("Expected a calibrated Roman WFI L2 imaging exposure")
    detector, band = instrument.get("detector"), instrument.get("optical_element")
    if detector not in _DETECTORS or band not in _FILTERS:
        raise FrameError("Unknown Roman WFI detector or imaging filter")
    truncated = exposure.get("truncated")
    if (
        not isinstance(truncated, (bool, np.bool_))
        or truncated
        or exposure.get("engineering_quality") != "OK"
    ):
        raise FrameError(
            "Truncated exposure or missing or suspect engineering metadata"
        )
    problem = exposure.get("data_problem")
    if problem not in (None, "", "?", "N/A", "NONE"):
        raise FrameError("Roman exposure carries a data problem code")

    warnings = []
    if problem == "?":
        warnings.append("The archive did not assign an exposure problem code.")
    if exposure.get("hga_move"):
        warnings.append(
            "High-gain antenna motion during exposure. Check pointing stability."
        )
    if allow_partial_ramps:
        warnings.append(
            "Partial ramp sensitivity test. Saturation or jump flags retained without other flags. "
            "Check event depths and positions in strictly masked data."
        )
    elif allow_recovered_jumps:
        warnings.append("Jump-only pixels retained. Compare against strict DQ masking.")
    if (meta.get("program") or {}).get("category") == "COM":
        warnings.append(
            "Commissioning exposure. Check detector artifacts, jitter and calibration changes."
        )
    timing = ExposureTiming.from_metadata(meta)
    exposure_s = _number(
        exposure.get("effective_exposure_time"), "effective exposure time"
    )
    if exposure_s <= 0 or exposure_s > timing.provenance["elapsed_s"] + 0.01:
        raise FrameError("Invalid effective exposure time")
    unit, calibration = _calibration(meta, warnings)
    if use_uniform_ramps:
        # The romancal 1.2.0 flux step scales data and err but omits dumo.
        # Require unambiguous native units instead of guessing how to rescale it.
        if unit != "DN/s":
            raise FrameError(
                "Uniform ramps require a DN/s image with matching dumo units"
            )
        warnings.extend(
            [
                "Uniform ramp sensitivity test. The data + dumo fit includes reads affected by true jumps. "
                "Compare event depths and positions against the original rates.",
                "Uniform rates use the archived optimal-fit error as a weighting proxy. "
                "Reassess uncertainties and signal significance independently.",
            ]
        )
    shape = _plane(root, "data").shape
    astrometry = _validate_wcs(meta, shape)
    data, err, dq, usable, quality = _pixels(
        root, shape, allow_recovered_jumps, allow_partial_ramps, use_uniform_ramps
    )
    if (
        use_uniform_ramps
        and quality["dumo_usable_zero_pixels"] == quality["usable_pixels"]
    ):
        warnings.append(
            "All usable DUMO corrections are zero. No change in ramp weighting can be measured."
        )
    provenance = {
        "ramp": {
            "method": "uniform" if use_uniform_ramps else "optimal",
            "expression": "data + dumo" if use_uniform_ramps else "data",
            "error_source": "err",
            "error_is_proxy": use_uniform_ramps,
        },
        "filename": str(meta.get("filename") or ""),
        "file_date": str(meta.get("file_date") or ""),
        "origin": str(meta.get("origin") or ""),
        "roman_tag": str(getattr(root, "tag", "")),
        "detector": str(detector),
        "filter": str(band),
        "shape": list(shape),
        "exposure_s": exposure_s,
        "observation": _scalars(
            meta, "observation", ("program", "observation_id", "visit_id", "exposure")
        ),
        "exposure": _scalars(
            meta,
            "exposure",
            (
                "engineering_quality",
                "truncated",
                "data_problem",
                "hga_move",
                "exposure_time",
                "frame_time",
                "ma_table_name",
                "nresultants",
            ),
        ),
        "guide_star": _scalars(
            meta, "guide_star", ("jitter_major", "jitter_minor", "jitter_quality")
        ),
        "timing": timing.provenance,
        "astrometry": astrometry,
        "quality": quality,
        "warnings": warnings + timing.provenance["warnings"],
        **calibration,
    }
    return RomanFrame(
        data,
        err,
        dq,
        usable,
        detector,
        band,
        unit,
        exposure_s,
        timing,
        provenance,
        meta["wcs"],
    )


def read_frame(
    path: str | Path,
    *,
    allow_recovered_jumps: bool = False,
    allow_partial_ramps: bool = False,
    use_uniform_ramps: bool = False,
) -> RomanFrame:
    """Read a local, self-contained MAST WFI L2 ASDF file with block verification.

    Reject all flagged pixels by default. The first sensitivity check retains
    JUMP_DET alone. Partial ramps additionally admit SATURATED alone or combined
    with JUMP_DET. Both reject DO_NOT_USE, other flags and unusable errors.
    Uniform weighting is a separate DN/s sensitivity test using data + dumo
    with the original error as a proxy. It never enables jump recovery or
    permits saturation by itself. It cannot be combined with partial ramps.
    """
    import asdf

    if any(
        type(flag) is not bool
        for flag in (
            allow_recovered_jumps,
            allow_partial_ramps,
            use_uniform_ramps,
        )
    ):
        raise FrameError("WFI quality options must be booleans")
    if use_uniform_ramps and allow_partial_ramps:
        raise FrameError(
            "Uniform ramps include saturated reads and cannot use partial ramps"
        )
    path = Path(path)
    if not path.is_file():
        raise FrameError("Expected a local WFI ASDF file")
    try:
        with asdf.config_context() as config:
            # ASDF 6 disables automatic validation by default. Keep RAD checks enabled.
            config.validate_on_read = True
            with asdf.open(
                path, memmap=False, lazy_load=True, validate_checksums=True
            ) as af:
                frame = _decode(
                    _section(af.tree, "roman"),
                    allow_recovered_jumps,
                    allow_partial_ramps,
                    use_uniform_ramps,
                )
                frame.provenance["size_bytes"] = path.stat().st_size
                frame.provenance["asdf"] = {
                    "reader_version": asdf.__version__,
                    "standard_version": str(af.version),
                    "writer_version": str(
                        af.tree.get("asdf_library", {}).get("version", "")
                    ),
                }
                return frame
    except (FrameError, MemoryError):
        raise
    except Exception as exc:
        # ASDF, YAML, compression and GWCS plugins use different error types.
        raise FrameError(f"Cannot decode Roman L2 ASDF ({type(exc).__name__})") from exc
