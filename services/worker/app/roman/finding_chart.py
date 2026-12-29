"""Project the catalog check and image offset into a chart centered on the target.

Points are reports, not an inferred list of unique astrophysical objects. The
comparison positions, with their explicit epochs, come from the stored check.
"""

from __future__ import annotations

import math


def _number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _position(row, prefix="at_"):
    if not isinstance(row, dict):
        return None
    ra, dec = (row.get(prefix + name + "_deg") for name in ("ra", "dec"))
    if _number(ra) and _number(dec) and 0 <= ra < 360 and -90 <= dec <= 90:
        return ra, dec
    return None


def _entries(catalogs):
    yield "host", catalogs.get("host")
    for key, role in (("matches", "report"), ("neighbors", "neighbor")):
        for item in catalogs.get(key) or []:
            yield role, item


def available(catalogs):
    return bool(
        isinstance(catalogs, dict)
        and _position(catalogs.get("target"), "")
        and any(_position(obj) for _, obj in _entries(catalogs))
    )


def prepare(context):
    """Freeze offsets for a portable chart. Do not propagate a position twice."""
    catalogs = (context or {}).get("catalogs")
    if not available(catalogs):
        return None
    from astropy.coordinates import SkyCoord
    from astropy import units as u

    position = catalogs["target"]
    origin = SkyCoord(*_position(position, ""), unit=u.deg, frame="icrs")
    stars = [
        (role, obj, xy) for role, obj in _entries(catalogs) if (xy := _position(obj))
    ]
    sources = SkyCoord(
        [pos[0] for _, _, pos in stars],
        [pos[1] for _, _, pos in stars],
        unit=u.deg,
        frame="icrs",
    )
    east, north = origin.spherical_offsets_to(sources)
    rows = []
    for (role, star, _), dx, dy in zip(stars, east.arcsec, north.arcsec, strict=True):
        rows.append(
            {
                "role": role,
                "name": str(star.get("name") or "Unnamed report"),
                "catalog": str(star.get("catalog") or "Unknown"),
                "east_arcsec": float(dx),
                "north_arcsec": float(dy),
                "position_method": str(star.get("position_method") or "unspecified"),
                "error_bound_arcsec": star.get("astrometric_error_bound_arcsec"),
                "possible_blend": star.get("could_mimic"),
            }
        )
    # Use the measured *relative* east/north offsets, not absolute coordinates
    # at a different epoch. Never attach a fit to an unresolved difference.
    location = context.get("localization") or {}
    if not location:
        location = (context.get("paired_photometry") or {}).get(
            "fixed_localization"
        ) or {}
    variation = location.get("variation")
    if variation:
        location = variation
    sky = location.get("sky") or {}
    if location.get("status") in {"consistent", "off_target"} and all(
        _number(sky.get(k)) for k in ("east_arcsec", "north_arcsec")
    ):
        rows.append(
            {
                "role": "variation" if variation else "event",
                "name": "Partial change" if variation else "Difference center",
                "catalog": "Roman WFI",
                "east_arcsec": sky["east_arcsec"],
                "north_arcsec": sky["north_arcsec"],
                "position_method": "detector_relative",
                "error_bound_arcsec": sky.get("relative_error_arcsec"),
                "possible_blend": None,
            }
        )
    return {
        "target_ra_deg": position["ra_deg"],
        "target_dec_deg": position["dec_deg"],
        "comparison_jyear": position.get("comparison_jyear"),
        "points": rows,
    }
