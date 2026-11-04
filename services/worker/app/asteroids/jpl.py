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
NEAR_ARCSEC = 30.0  # as identification.NEAR_ARCSEC: a listed object this close must be tested


def _command(identity):
    # Numbers name small bodies with a trailing semicolon; others are designations.
    return f"{identity};" if identity.isdigit() else f"DES={identity};" + ("CAP;NOFRAG" if "/" in identity else "")


def _receipt(endpoint, params, raw):
    return {"endpoint": endpoint, "parameters": params, "retrieved_at": now(), "sha256": hashlib.sha256(raw).hexdigest()}


def horizons(identity, observations, observer="W84"):
    """Predicted astrometric position and 3-sigma uncertainty at each measured epoch."""
    params = {"format": "json", "COMMAND": f"'{_command(identity)}'", "OBJ_DATA": "NO", "MAKE_EPHEM": "YES",
              "EPHEM_TYPE": "OBSERVER", "CENTER": f"'{observer}'", "TIME_TYPE": "'UT'", "QUANTITIES": "'1,36'",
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


def field(observation, observer="W84"):
    """Every known small body JPL places near the track at its first exposure."""
    ra, dec = observation["ra"] / 15, abs(observation["dec"])
    hms = f"{int(ra):02d}-{int(ra * 60 % 60):02d}-{ra * 3600 % 60:05.2f}"
    dms = ("M" if observation["dec"] < 0 else "") + f"{int(dec):02d}-{int(dec * 60 % 60):02d}-{dec * 3600 % 60:04.1f}"
    params = {"mpc-code": observer, "obs-time": f"{observation['mjd_utc'] + 2400000.5:.9f}", "fov-ra-center": hms, "fov-dec-center": dms,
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


def check(track, observer="W84"):
    """Gather JPL evidence for an ambiguous track. Network only; decisions live in identification."""
    from .identification import identities
    items = [i for i in identities(track["observations"], (track.get("known_object_check") or {}).get("matches", []))
             if i["result"] in {"uncertain", "close"}]
    if len(items) > MAX_IDENTITIES: return {"state": "skipped", "checked_at": now(), "reason": f"{len(items)} uncertain catalog identities"}
    ends = [track["observations"][0], track["observations"][-1]]
    nearby = field(track["observations"][0], observer)
    # SkyBoT's cone can omit an object JPL lists on the track; test those orbits too.
    tested = {a for i in items for a in [i["id"], *i.get("aliases", [])]}
    extra = []
    for item in nearby["objects"]:
        identity = designation(item["name"])
        if item["separation_arcsec"] <= NEAR_ARCSEC and identity and not tested & set(identity) and identity[0] not in [e[0] for e in extra]:
            extra.append(identity)
    if len(items) + len(extra) > MAX_IDENTITIES: return {"state": "skipped", "checked_at": now(), "reason": f"{len(items) + len(extra)} uncertain catalog identities"}
    return {"state": "complete", "service": "JPL Horizons and SB Identification", "checked_at": now(), "observer": observer,
            "identities": [horizons(i["id"], ends, observer) for i in items]
                          + [{**horizons(e[0], ends, observer), "name": e[-1], "source": "field"} for e in extra],
            "field": nearby}


def designation(name):
    """(identity, designation) from an SB Identification name: '12345 Name (2000 AB1)', '(2020 RT111)' or 'C/2020 F3'."""
    text = name.strip()
    number = re.match(r"^(\d+)\b", text)
    inner = re.search(r"\(([^()]+)\)\s*$", text)
    provisional = inner.group(1).strip() if inner else None if number else text
    if number: return (number.group(1), provisional) if provisional else (number.group(1),)
    return (provisional,) if provisional else None


def verdict(observations, evidence, lost_arcsec, close_arcsec=2.0, precise_arcsec=2.0):
    """Per identity: on the track (match), ruled out, lost (position unknown), or still possible."""
    by_exposure = {o["exposure"]: o for o in observations}
    results = {}
    for item in evidence.get("identities", []):
        if item.get("state") != "complete": results[item["identity"]] = {"result": "possible"}; continue
        worst = max(e["sigma3_arcsec"] for e in item["epochs"])
        far, offsets = [], []
        for epoch in item["epochs"]:
            obs = by_exposure[epoch["exposure"]]
            separation = math.hypot(((epoch["ra"] - obs["ra"] + 180) % 360 - 180) * math.cos(math.radians(obs["dec"])),
                                    epoch["dec"] - obs["dec"]) * 3600
            far.append(separation > max(close_arcsec, epoch["sigma3_arcsec"] + 3 * obs.get("uncertainty_arcsec", .3)))
            offsets.append(separation)
        on_track = worst <= precise_arcsec and max(offsets) <= close_arcsec
        results[item["identity"]] = {"result": "lost" if worst > lost_arcsec else "ruled_out" if any(far) else "match" if on_track else "possible",
                                     "sigma3_arcsec": worst, "max_separation_arcsec": max(offsets)}
    return results
