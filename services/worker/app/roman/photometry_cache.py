"""Portable single-exposure photometry, with optional sections of native stamps."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntFlag
import hashlib
import json
import os
from pathlib import Path
import tempfile

import numpy as np

from .models import Source, identifier, json_safe

RADIUS = 6
SIDE = RADIUS * 2 + 1
_GROUP = 32
_SCHEMA = "roman.forced.v1"


class Quality(IntFlag):
    OUTSIDE = 1
    MASKED_CORE = 2
    FEW_PIXELS = 4
    CONFUSED = 8
    FAILED_FIT = 16
    OVERCROWDED = 32


ROW_DTYPE = np.dtype(
    [
        ("identity", "S32"),
        ("x", "<f8"),
        ("y", "<f8"),
        ("bjd_tdb", "<f8"),
        ("flux", "<f8"),
        ("error", "<f8"),
        ("quality", "<u4"),
        ("core_dq", "<u4"),
        ("mask_dq", "<u4"),
        ("aperture_flux", "<f8"),
        ("aperture_error", "<f8"),
        ("background", "<f8"),
        ("gradient_x", "<f8"),
        ("gradient_y", "<f8"),
        ("reduced_chi2", "<f8"),
        ("effective_chi2", "<f8"),
        ("confusion_noise", "<f8"),
        ("centroid_dx", "<f8"),
        ("centroid_dy", "<f8"),
        ("neighbors", "<u2"),
        ("nearest_px", "<f8"),
        ("blend_fraction", "<f8"),
        ("masked_fraction", "<f8"),
        ("information_fraction", "<f8"),
        ("covariance_inflation", "<f8"),
        ("robust_outliers", "<u2"),
        ("scene_flux", "<f8"),
        ("scene_error", "<f8"),
        ("confusion_ratio", "<f8"),
    ]
)

STAMP_DTYPE = np.dtype([("data", "<f4"), ("err", "<f4"), ("dq", "<u4"), ("psf", "<f4")])


def source_identity(source: Source):
    """Verify that resuming reduction cannot silently reassign an astrometric ID."""
    keys = (
        ("x_px", "y_px")
        if source.ra_deg is None
        else ("ref_epoch", "pmra_masyr", "pmdec_masyr")
    )
    values = [source.ra_deg, source.dec_deg, *(source.metadata.get(k) for k in keys)]
    coords = [None if item is None else float(item) for item in values]
    return hashlib.sha256(
        json.dumps([source.source_id, coords], allow_nan=False).encode()
    ).digest()


def atomic_save(path: Path, **values):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".photometry-", delete=False
    )
    try:
        with tmp:
            np.savez_compressed(tmp, **values)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


@dataclass(frozen=True, eq=False)
class FramePhotometry:
    exposure_id: str
    detector: str
    filter: str
    unit: str
    exposure_s: float
    mid_mjd_utc: float
    source_ids: np.ndarray
    rows: np.ndarray
    provenance: dict
    stamps: np.ndarray | None = None
    sky: np.ndarray | None = None

    def __post_init__(self):
        identifier(self.exposure_id, "exposure ID", 512)
        identifier(self.detector, "detector", 64)
        identifier(self.filter, "filter", 64)
        n = len(self.source_ids)
        if (
            self.rows.dtype != ROW_DTYPE
            or self.rows.shape != (n,)
            or self.source_ids.shape != (n,)
            or self.source_ids.dtype.kind != "U"
            or len(set(self.source_ids)) != n
            or n == 0
        ):
            raise ValueError("Frame requires one photometry row per unique source ID.")
        if (
            not np.isfinite([self.exposure_s, self.mid_mjd_utc]).all()
            or self.exposure_s <= 0
        ):
            raise ValueError("Expected a valid MJD and positive exposure duration.")
        if self.stamps is not None and (
            self.stamps.dtype != STAMP_DTYPE or self.stamps.shape != (n, SIDE, SIDE)
        ):
            raise ValueError("Invalid detector stamps.")
        if self.sky is not None and (
            self.sky.shape != (n, 6) or self.sky.dtype.kind != "f"
        ):
            raise ValueError("Invalid local sky mapping.")

    @property
    def flux(self):
        return self.rows["flux"]

    @property
    def error(self):
        return self.rows["error"]

    @property
    def x(self):
        return self.rows["x"]

    @property
    def y(self):
        return self.rows["y"]

    @property
    def quality(self):
        return self.rows["quality"]

    @property
    def valid(self):
        return (
            (self.quality == 0)
            & np.isfinite(self.flux)
            & np.isfinite(self.error)
            & (self.error > 0)
        )

    def _header(self):
        return {
            "schema": _SCHEMA,
            "exposure_id": self.exposure_id,
            "detector": self.detector,
            "filter": self.filter,
            "unit": self.unit,
            "exposure_s": self.exposure_s,
            "mid_mjd_utc": self.mid_mjd_utc,
            "provenance": self.provenance,
        }

    def summary(self):
        valid = self.valid
        return json_safe(
            {
                **self._header(),
                "source_count": len(valid),
                "valid_count": valid.sum(),
                "bjd_count": np.isfinite(self.rows["bjd_tdb"]).sum(),
                "median_snr": np.median(self.flux[valid] / self.error[valid])
                if valid.any()
                else None,
                "median_reduced_chi2": np.median(self.rows["reduced_chi2"][valid])
                if valid.any()
                else None,
                "median_effective_chi2": np.median(self.rows["effective_chi2"][valid])
                if valid.any()
                else None,
                "valid_flagged_cores": int(
                    np.count_nonzero(valid & (self.rows["core_dq"] != 0))
                ),
                "quality_counts": {
                    flag.name: np.count_nonzero(self.quality & flag) for flag in Quality
                },
            }
        )

    def save(self, path: Path):
        sections = {}
        if self.stamps is not None:
            sections = {
                f"stamps_{i // _GROUP}": self.stamps[i : i + _GROUP]
                for i in range(0, len(self.rows), _GROUP)
            }
        if self.sky is not None:
            sections["sky"] = self.sky
        atomic_save(
            path,
            header=json.dumps(json_safe(self._header()), allow_nan=False),
            source_ids=self.source_ids,
            rows=self.rows,
            **sections,
        )


def _read_index(file):
    header = json.loads(file["header"].item())
    if header.pop("schema", None) != _SCHEMA:
        raise ValueError(
            "Incompatible Roman photometry cache. Re-extract this exposure."
        )
    rows = file["rows"]
    # Early commissioning caches contain the pure PSF and uncorrected
    # aperture only. Never synthesize corrected measurements from these.
    if rows.dtype == np.dtype(ROW_DTYPE.descr[:-3]):
        upgraded = np.empty(rows.shape, dtype=ROW_DTYPE)
        for k in ROW_DTYPE.names:
            upgraded[k] = rows[k] if k in rows.dtype.names else np.nan
        rows = upgraded
    return {
        **header,
        "rows": rows,
        "source_ids": file["source_ids"],
        "sky": file["sky"] if "sky" in file.files else None,
    }


def load_frame_photometry(path: Path, *, keep_stamps: bool = True):
    """Reopen the exact extraction. Curve builds skip all image decompression."""
    with np.load(path, allow_pickle=False) as data:
        index = _read_index(data)
        stamps = None
        if keep_stamps and "stamps_0" in data.files:
            stamps = np.concatenate(
                [
                    data[f"stamps_{i // _GROUP}"]
                    for i in range(0, len(index["rows"]), _GROUP)
                ]
            )
        return FramePhotometry(**index, stamps=stamps)


def read_measurement(item: FramePhotometry | Path):
    if isinstance(item, FramePhotometry):
        return item
    return load_frame_photometry(item, keep_stamps=False)


def read_stamp(item: FramePhotometry | Path, index: int):
    if isinstance(item, FramePhotometry):
        return None if item.stamps is None else item.stamps[index]
    with np.load(item, allow_pickle=False) as data:
        if "stamps_0" not in data.files:
            return None
        stamp = data[f"stamps_{index // _GROUP}"][index % _GROUP].copy()
        if stamp.shape != (SIDE, SIDE) or stamp.dtype != STAMP_DTYPE:
            raise ValueError("Invalid cached stamp section.")
        return stamp
