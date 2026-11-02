"""Current JPL orbits for identities SkyBoT cannot rule out.

SkyBoT's orbit uncertainties can be far larger than current orbits support, so
an object that no known asteroid could be ends up merely "ambiguous". Horizons
gives each named identity's present-day prediction and 3-sigma uncertainty;
the SB Identification service lists every known object near the track.
"""
from __future__ import annotations

import hashlib
import json
import math
import re

from .archive import ArchiveError, download
from ..rubin.storage import now

HORIZONS = "https://ssd.jpl.nasa.gov/api/horizons.api"
IDENTIFY = "https://ssd-api.jpl.nasa.gov/sb_ident.api"
FIELD_DEGREES = .02  # half-width; any listed object this close stays a possible identity
MAX_IDENTITIES = 20


def _command(identity):
    # Numbers name small bodies with a trailing semicolon; others are designations.
    return f"{identity};" if identity.isdigit() else f"DES={identity};" + ("CAP;NOFRAG" if "/" in identity else "")


def _receipt(endpoint, params, raw):
    return {"endpoint": endpoint, "parameters": params, "retrieved_at": now(), "sha256": hashlib.sha256(raw).hexdigest()}


def horizons(identity, observations):
    """Predicted astrometric position and 3-sigma uncertainty at each measured epoch."""
    params = {"format": "json", "COMMAND": f"'{_command(identity)}'", "OBJ_DATA": "NO", "MAKE_EPHEM": "YES",
              "EPHEM_TYPE": "OBSERVER", "CENTER": "'W84'", "TIME_TYPE": "'UT'", "QUANTITIES": "'1,36'",
              "ANG_FORMAT": "'DEG'", "EXTRA_PREC": "'YES'",
              "TLIST": " ".join(f"'{o['mjd_utc'] + 2400000.5:.9f}'" for o in observations)}
    raw = download(HORIZONS, params=params, limit=500_000)
    try:
        text = json.loads(raw)["result"]
        block = text.split("$$SOE", 1)[1].split("$$EOE", 1)[0]
    except (ValueError, KeyError, IndexError):
        return {"identity": identity, "state": "unresolved", "receipt": _receipt(HORIZONS, params, raw)}
    epochs = []
    for line, obs in zip([l for l in block.splitlines() if l.strip()], observations):
        values = re.findall(r"-?\d+\.\d+|n\.a\.", line)[-4:]
        if len(values) != 4 or "n.a." in values: return {"identity": identity, "state": "unresolved", "receipt": _receipt(HORIZONS, params, raw)}
        ra, dec, sigma_ra, sigma_dec = map(float, values)
        epochs.append({"exposure": obs["exposure"], "ra": ra, "dec": dec, "sigma3_arcsec": max(sigma_ra, sigma_dec)})
    if len(epochs) != len(observations): return {"identity": identity, "state": "unresolved", "receipt": _receipt(HORIZONS, params, raw)}
    return {"identity": identity, "state": "complete", "epochs": epochs, "receipt": _receipt(HORIZONS, params, raw)}


def field(observation):
    """Every known small body JPL places near the track at its first exposure."""
    ra, dec = observation["ra"] / 15, abs(observation["dec"])
    hms = f"{int(ra):02d}-{int(ra * 60 % 60):02d}-{ra * 3600 % 60:05.2f}"
    dms = ("M" if observation["dec"] < 0 else "") + f"{int(dec):02d}-{int(dec * 60 % 60):02d}-{dec * 3600 % 60:04.1f}"
    params = {"mpc-code": "W84", "obs-time": f"{observation['mjd_utc'] + 2400000.5:.9f}", "fov-ra-center": hms, "fov-dec-center": dms,
              "fov-ra-hwidth": FIELD_DEGREES, "fov-dec-hwidth": FIELD_DEGREES, "two-pass": "true", "suppress-first-pass": "true",
              "req-elem": "false", "vmag-lim": 26}
    # The two-pass search integrates every nearby orbit and can take minutes.
    raw = download(IDENTIFY, params=params, limit=500_000, timeout=300)
    try:
        data = json.loads(raw)
        names = data.get("fields_second", [])
        rows = [dict(zip(names, row)) for row in data.get("data_second_pass", [])]
        objects = [{"name": r["Object name"], "separation_arcsec": float(r['Dist. from center Norm (")'])} for r in rows]
    except (ValueError, KeyError, TypeError):
        raise ArchiveError("JPL returned incomplete field evidence") from None
    return {"exposure": observation["exposure"], "objects": objects, "receipt": _receipt(IDENTIFY, params, raw)}


def check(track):
    """Gather JPL evidence for an ambiguous track. Network only; decisions live in identification."""
    from .identification import identities
    items = [i for i in identities(track["observations"], (track.get("known_object_check") or {}).get("matches", []))
             if i["result"] == "uncertain"]
    if len(items) > MAX_IDENTITIES: return {"state": "skipped", "checked_at": now(), "reason": f"{len(items)} uncertain catalog identities"}
    ends = [track["observations"][0], track["observations"][-1]]
    return {"state": "complete", "service": "JPL Horizons and SB Identification", "checked_at": now(),
            "identities": [horizons(i["id"], ends) for i in items], "field": field(track["observations"][0])}


def verdict(observations, evidence, lost_arcsec):
    """Per identity: ruled out, lost (position unknown), or still possible."""
    by_exposure = {o["exposure"]: o for o in observations}
    results = {}
    for item in evidence.get("identities", []):
        if item.get("state") != "complete": results[item["identity"]] = {"result": "possible"}; continue
        worst = max(e["sigma3_arcsec"] for e in item["epochs"])
        far = []
        for epoch in item["epochs"]:
            obs = by_exposure[epoch["exposure"]]
            separation = math.hypot(((epoch["ra"] - obs["ra"] + 180) % 360 - 180) * math.cos(math.radians(obs["dec"])),
                                    epoch["dec"] - obs["dec"]) * 3600
            far.append(separation > max(2.0, epoch["sigma3_arcsec"] + 3 * obs.get("uncertainty_arcsec", .3)))
        results[item["identity"]] = {"result": "lost" if worst > lost_arcsec else "ruled_out" if any(far) else "possible",
                                     "sigma3_arcsec": worst}
    return results
