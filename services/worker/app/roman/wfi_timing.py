"""Roman WFI UTC exposure midpoints and source-dependent barycentric light time."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from astropy import units as u
from astropy.constants import c
from astropy.coordinates import get_body_barycentric_posvel
from astropy.time import Time

_C_KM_S = c.to_value(u.km / u.s)
_MAX_PROPAGATION_S = 300.0


class FrameError(ValueError):
    """An exposure cannot be interpreted safely for Roman photometry."""


def _utc(value: Any, name: str) -> Time:
    if isinstance(value, str):
        try:
            value = Time(value, format="isot", scale="utc")
        except ValueError as exc:
            raise FrameError(f"Invalid UTC exposure {name}") from exc
    if (
        not isinstance(value, Time)
        or not value.isscalar
        or value.scale != "utc"
        or not np.isfinite(value.mjd)
    ):
        raise FrameError(f"Expected scalar UTC exposure {name}")
    return value


def _number(value: Any, name: str) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (float, int, np.floating, np.integer)
    ):
        raise FrameError(f"Missing or invalid {name}")
    number = float(value)
    if not np.isfinite(number):
        raise FrameError(f"Nonfinite {name}")
    return number


def _spacecraft_position(
    ephem: Any, midpoint: Time
) -> tuple[tuple[float, ...], dict[str, Any]]:
    """Propagate the RAD barycentric state by a short interval in SI seconds."""
    if not isinstance(ephem, Mapping):
        raise FrameError("No Roman ephemeris")
    frame = ephem.get("ephemeris_reference_frame")
    if frame not in ("ICRS/BCRS", "BCRS"):
        raise FrameError("Roman ephemeris is not in a recognized barycentric frame")
    kind = ephem.get("type")
    if kind not in ("DEFINITIVE", "PREDICTED"):
        raise FrameError("Unknown Roman ephemeris type")
    epoch = _number(ephem.get("time"), "ephemeris MJD UTC")
    if abs(midpoint.utc.mjd - epoch) > 1:
        raise FrameError("Roman ephemeris too far from exposure midpoint")
    state_time = Time(epoch, format="mjd", scale="utc")
    dt_s = float((midpoint - state_time).to_value(u.s))
    if abs(dt_s) > _MAX_PROPAGATION_S:
        raise FrameError("Roman ephemeris too far from exposure midpoint")

    def vector(prefix: str) -> np.ndarray:
        fields = (f"{prefix}_{axis}" for axis in "xyz")
        return np.array([_number(ephem.get(key), f"ephemeris {key}") for key in fields])

    r, v = vector("spatial"), vector("velocity")
    # The built-in Earth ephemeris is only a sanity check on units, frame and epoch.
    # It must never substitute for a missing spacecraft position or velocity.
    earth, earth_v = get_body_barycentric_posvel(
        "earth", state_time, ephemeris="builtin"
    )
    separation = np.linalg.norm(r - earth.xyz.to_value(u.km))
    speed = np.linalg.norm(v - earth_v.xyz.to_value(u.km / u.s))
    if not (10_000 < separation < 5_000_000 and speed < 5.0):
        raise FrameError(
            "Position or velocity inconsistent with a Roman spacecraft ephemeris"
        )
    propagated = r + dt_s * v
    return tuple(propagated.tolist()), {
        "type": str(kind),
        "reference_frame": str(frame),
        "epoch_mjd_utc": epoch,
        "position_km": r.tolist(),
        "velocity_km_s": v.tolist(),
        "midpoint_position_km": propagated.tolist(),
        "propagation_s": dt_s,
        "earth_distance_km": float(separation),
    }


def _sky(ra_deg: Any, dec_deg: Any) -> tuple[np.ndarray, np.ndarray]:
    ra, dec = np.broadcast_arrays(
        np.asarray(ra_deg, dtype=float), np.asarray(dec_deg, dtype=float)
    )
    if not (np.all(np.isfinite(ra)) and np.all(np.isfinite(dec))):
        raise FrameError("Nonfinite sky coordinates")
    if np.any((ra < 0) | (ra > 360) | (np.abs(dec) > 90)):
        raise FrameError("Coordinates outside ICRS degree ranges")
    return ra, dec


@dataclass(frozen=True, slots=True)
class ExposureTiming:
    """One UTC timestamp and its optional Roman barycentric state.

    Use from_metadata for either the ASDF meta node or the equivalent
    exposure and ephemeris fields from MAST. UTC remains available when
    the trajectory is missing or unusable.
    """

    mid_mjd_utc: float
    provenance: dict[str, Any]
    _jd1: float = field(repr=False)
    _jd2: float = field(repr=False)
    _position_km: tuple[float, ...] | None = field(repr=False)

    @classmethod
    def from_metadata(cls, meta: Mapping[str, Any]) -> ExposureTiming:
        exposure = meta.get("exposure")
        if not isinstance(exposure, Mapping):
            raise FrameError("Missing Roman exposure metadata")
        start = _utc(exposure.get("start_time"), "start_time")
        end = _utc(exposure.get("end_time"), "end_time")
        elapsed = end - start
        elapsed_s = float(elapsed.to_value(u.s))
        if elapsed_s <= 0 or elapsed_s > 86400:
            raise FrameError("Invalid exposure interval")
        midpoint = start + 0.5 * elapsed
        warnings = [
            "UTC interval midpoint. No per-pixel readout or ramp weighting correction."
        ]
        reason = None
        try:
            if exposure.get("engineering_quality") == "SUSPECT":
                raise FrameError("Suspect engineering metadata")
            position, state = _spacecraft_position(meta.get("ephemeris"), midpoint)
        except FrameError as exc:
            position, state, reason = None, None, str(exc)
            warnings.append(reason)
        if state and state["type"] == "PREDICTED":
            warnings.append(
                "Predicted Roman trajectory. Recheck timing with the definitive ephemeris."
            )
        mjd = float(midpoint.utc.mjd)
        tdb = midpoint.tdb
        provenance = {
            "start_mjd_utc": float(start.mjd),
            "end_mjd_utc": float(end.mjd),
            "mid_mjd_utc": mjd,
            "elapsed_s": elapsed_s,
            "ephemeris": state,
            "bjd_unavailable_reason": reason,
            "bjd_method": "UTC to TDB plus projected Roman barycentric light time"
            if state
            else None,
            "warnings": warnings,
        }
        return cls(mjd, provenance, float(tdb.jd1), float(tdb.jd2), position)

    @property
    def has_barycentric_time(self) -> bool:
        return self._position_km is not None

    def bjd_tdb(self, ra_deg: Any, dec_deg: Any) -> np.ndarray | float:
        """Return absolute BJD_TDB for distant sources at the given ICRS directions."""
        if self._position_km is None:
            raise FrameError(
                f"BJD_TDB unavailable. {self.provenance['bjd_unavailable_reason']}"
            )
        ra, dec = _sky(ra_deg, dec_deg)
        ra, dec = np.deg2rad(ra), np.deg2rad(dec)
        x, y, z = self._position_km
        projection_km = np.cos(dec) * (x * np.cos(ra) + y * np.sin(ra)) + z * np.sin(
            dec
        )
        # Group small terms first to avoid rounding twice to single-float JD.
        result = self._jd1 + (self._jd2 + projection_km / (_C_KM_S * 86400.0))
        return float(result) if result.ndim == 0 else result
