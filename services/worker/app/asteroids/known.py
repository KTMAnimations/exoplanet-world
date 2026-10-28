"""Independent, topocentric known-object checks after blind pixel association."""
from __future__ import annotations

import json
import math
from pathlib import Path

import astropy.units as u
from astropy.coordinates import SkyCoord

from .archive import ArchiveError, download
from ..rubin.storage import atomic_json, digest, file_hash, now, read_json

ENDPOINT = "https://ssp.imcce.fr/webservices/skybot/api/conesearch.php"


def cone(ra, dec, mjd, directory):
    # A 0.25-degree cone includes a margin around the entire 6-arcmin field.
    # Disable SkyBoT's default uncertainty cut: uncertain known objects must
    # remain possible matches, not silently become apparent discoveries.
    params = {"RA": ra, "DEC": dec, "SR": .25, "TIME": mjd + 2400000.5,
              "-observer": "W84", "-filter": 0, "-objFilter": "111",
              "-refsys": "EQJ2000", "-mime": "json", "-output": "all", "-from": "ExoplanetWorld"}
    path = Path(directory) / (digest(params) + ".json")
    receipt = read_json(path.with_suffix(".receipt.json"))
    if receipt and path.exists():
        if file_hash(path) != receipt["sha256"]:
            raise ArchiveError("Known-object evidence failed its checksum")
        raw = path.read_bytes()
    else:
        raw = download(ENDPOINT, params=params, limit=2_000_000)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Validate before caching, including the successful empty-list case.
        parse(raw)
        path.write_bytes(raw)
        receipt = {"endpoint": ENDPOINT, "parameters": params, "retrieved_at": now(), "sha256": file_hash(path)}
        atomic_json(path.with_suffix(".receipt.json"), receipt)
    return parse(raw), receipt


def parse(raw):
    try:
        rows = json.loads(raw)
        if not isinstance(rows, list) or len(rows) >= 10000:
            raise ValueError()
        result = []
        for row in rows:
            coord = SkyCoord(row["RA (hms)"], row["DEC (dms)"], unit=(u.hourangle, u.deg), frame="icrs")
            error = float(row["Err (arcsec)"])
            if not all(math.isfinite(v) for v in (error,coord.ra.deg,coord.dec.deg)) or error < 0 or not row["Name"]:
                raise ValueError()
            result.append({"id": str(row.get("Num") or row["Name"]), "name": row["Name"],
                           "ra": float(coord.ra.deg), "dec": float(coord.dec.deg), "uncertainty_arcsec": error})
        return result
    except (ValueError, KeyError, TypeError):
        raise ArchiveError("The known-object service returned incomplete evidence") from None


def classify(observations, catalogs):
    """A secure match requires the same identity at every measured epoch.

    A partial or uncertainty-expanded match stays ambiguous. No match means
    only no match in this service's current catalog and search cone.
    """
    if any(o["exposure"] not in catalogs for o in observations):
        return {"catalog_status": "unchecked", "catalog_id": None, "known_object_check": {"state": "incomplete"}}
    matches, evidence = [], []
    uncertain = False
    for obs in observations:
        point = SkyCoord(obs["ra"] * u.deg, obs["dec"] * u.deg)
        found = set()
        for row in catalogs[obs["exposure"]]:
            separation = float(point.separation(SkyCoord(row["ra"] * u.deg, row["dec"] * u.deg)).arcsec)
            radius = max(2.0, 3 * math.hypot(row["uncertainty_arcsec"], obs.get("uncertainty_arcsec", .3)))
            if separation <= radius:
                found.add(row["id"])
                uncertain |= row["uncertainty_arcsec"] > 2 or separation > 2
                evidence.append({"exposure": obs["exposure"], **row, "separation_arcsec": separation, "radius_arcsec": radius})
        matches.append(found)
    common = set.intersection(*matches)
    secure = len(common) == 1 and all(len(m) == 1 for m in matches) and not uncertain
    status = "catalog_match" if secure else "ambiguous" if any(matches) else "unmatched"
    return {"catalog_status": status, "catalog_id": next(iter(common)) if secure else None,
            "known_object_check": {"state": "complete", "service": "SkyBoT", "observer": "W84", "matches": evidence,
                                   "scope": "Current catalog, 0.25-degree cone at every epoch; no match is not proof of discovery."}}
