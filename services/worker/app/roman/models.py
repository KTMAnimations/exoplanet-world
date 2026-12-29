"""Common science data shared by both Roman searches.

Times are absolute *days*, exposure times are *seconds*, and all angles here are
ICRS degrees. No guesses about a time scale, observer or flux zero point.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

import numpy as np

TIME_SYSTEMS = frozenset({"BJD_TDB", "MJD_UTC", "MJD_TDB", "JD_UTC", "JD_TDB"})


def json_safe(value: Any) -> Any:
    """Serialize evidence without writing invalid JSON or inventing finite values."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, (float, np.floating)):
        return float(value) if np.isfinite(value) else None
    if isinstance(value, np.ndarray):
        return json_safe(value.tolist())
    if isinstance(value, np.generic):
        return json_safe(value.item())
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    if isinstance(value, Mapping):
        return {str(k): json_safe(v) for k, v in value.items()}
    if dataclasses.is_dataclass(value):
        return {
            f.name: json_safe(getattr(value, f.name)) for f in dataclasses.fields(value)
        }
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, Enum):
        return json_safe(value.value)
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Unsupported evidence type {type(value).__name__}")


def identifier(value: str, name: str, max_length: int = 256) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > max_length
        or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in value)
    ):
        raise ValueError(f"Invalid {name}. Use 1 to {max_length} printable characters.")
    return value


@dataclass(frozen=True)
class Source:
    source_id: str
    ra_deg: float | None = None
    dec_deg: float | None = None
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        identifier(self.source_id, "source ID")
        if (self.ra_deg is None) != (self.dec_deg is None):
            raise ValueError(
                "Both RA and Dec are required when supplying sky coordinates."
            )
        if self.ra_deg is not None:
            if (
                not math.isfinite(self.ra_deg)
                or not 0 <= self.ra_deg < 360
                or not math.isfinite(self.dec_deg)
                or not -90 <= self.dec_deg <= 90
            ):
                raise ValueError("Invalid ICRS coordinates in degrees.")
        if not isinstance(self.metadata, dict):
            raise ValueError("Source metadata must be a mapping.")


@dataclass(frozen=True, eq=False)
class LightCurve:
    source: Source
    time: np.ndarray
    flux: np.ndarray
    error: np.ndarray
    band: np.ndarray
    exposure_s: np.ndarray
    quality: np.ndarray
    time_system: str
    flux_kind: str = "direct"
    reference_flux: np.ndarray | None = None
    metadata: dict = field(default_factory=dict)
    exposure_id: np.ndarray | None = None
    extras: dict[str, np.ndarray] = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.source, Source):
            raise TypeError("A Roman curve requires a Source.")
        if self.time_system not in TIME_SYSTEMS:
            raise ValueError(
                "Unsupported time standard. Use absolute days with an explicit scale."
            )
        if self.flux_kind not in {"direct", "difference"}:
            raise ValueError("Flux kind must be direct or difference.")
        if not isinstance(self.metadata, dict) or not isinstance(self.extras, dict):
            raise ValueError("Curve metadata and extra measurements must be mappings.")
        time = np.asarray(self.time, dtype=np.float64)
        if time.ndim != 1 or not np.isfinite(time).all():
            raise ValueError(
                "Observation times must be a finite one-dimensional array."
            )
        order = (
            np.argsort(time, kind="stable") if np.any(time[1:] < time[:-1]) else None
        )

        def normalize(name, array, dtype=None):
            values = np.asarray(array, dtype=dtype)
            if (
                values.ndim != 1
                or values.size != time.size
                or values.dtype.kind not in "buifSU"
            ):
                raise ValueError(
                    f"Invalid measurement column {name}. All columns must have the same length."
                )
            return values[order] if order is not None else values

        q = normalize("quality", self.quality)
        if q.size and (
            q.dtype.kind not in "biuf"
            or np.any(q < 0)
            or np.any(q > np.iinfo(np.uint32).max)
            or (
                q.dtype.kind == "f"
                and (not np.all(np.isfinite(q)) or np.any(q != np.floor(q)))
            )
        ):
            raise ValueError("Quality flags must be unsigned 32 bit integers.")
        object.__setattr__(self, "quality", q.astype(np.uint32, copy=False))
        for key in (
            "time",
            "flux",
            "error",
            "exposure_s",
            "reference_flux",
            "band",
            "exposure_id",
        ):
            a = getattr(self, key)
            if a is None and key in {"reference_flux", "exposure_id"}:
                continue
            object.__setattr__(
                self,
                key,
                normalize(
                    key, a, str if key in {"band", "exposure_id"} else np.float64
                ),
            )
        if (
            self.band.dtype.itemsize > 4 * 64
            or np.any(self.band == "")
            or (
                self.exposure_id is not None
                and self.exposure_id.dtype.itemsize > 4 * 512
            )
        ):
            raise ValueError("Invalid filter name or exposure identifier.")
        object.__setattr__(
            self,
            "extras",
            {
                identifier(k, "column name", 128): normalize(k, v)
                for k, v in self.extras.items()
            },
        )

    @property
    def source_id(self) -> str:
        return self.source.source_id

    @property
    def valid(self) -> np.ndarray:
        return (
            (self.quality == 0)
            & np.isfinite(self.flux)
            & np.isfinite(self.error)
            & (self.error > 0)
            & np.isfinite(self.exposure_s)
            & (self.exposure_s > 0)
        )

    @property
    def direct_flux(self) -> np.ndarray:
        if self.flux_kind == "direct":
            return self.flux
        if self.reference_flux is None:
            raise ValueError(
                "Transit depth requires direct flux or a measured reference flux."
            )
        return self.flux + self.reference_flux

    def subset(self, selector) -> LightCurve:
        idx = np.atleast_1d(np.arange(len(self.time))[selector])
        return dataclasses.replace(
            self,
            **{
                key: getattr(self, key)[idx]
                for key in (
                    "time",
                    "flux",
                    "error",
                    "band",
                    "exposure_s",
                    "quality",
                    "reference_flux",
                    "exposure_id",
                )
                if getattr(self, key) is not None
            },
            extras={k: v[idx] for k, v in self.extras.items()},
        )
