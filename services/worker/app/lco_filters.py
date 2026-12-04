"""Case-sensitive LCO passbands shared with submission validation.

Standard bands use EXOTIC 4.3.1's registered LCO definitions. Camera-specific
bands use LCO's nominal specifications, never a similarly named standard band.
"""
import json
from pathlib import Path
import re

CATALOG = json.loads(Path(__file__).with_name("lco-filters.json").read_text())
INSTRUMENTS = json.loads(Path(__file__).with_name("lco-instruments.json").read_text())


def is_qhy_camera(header):
    """LCO documents sqXX as QHY600 on DeltaRho 350, not a fixed site list.

    Cameras move between sites and new IDs are commissioned. Original FITS
    identity follows the archived observation, including historical deployments.
    Equipment setup still checks the documented sensor geometry and pixel scale.
    """
    site, camera, telescope = (str(header.get(key, "")).strip().lower() for key in ("SITEID", "INSTRUME", "TELID"))
    return (str(header.get("ORIGIN", "")).strip().upper() == "LCOGT"
            and re.fullmatch(r"[a-z]{3}", site) is not None
            and re.fullmatch(INSTRUMENTS["qhy_camera_pattern"], camera) is not None
            and re.fullmatch(r"0m4[a-c]", telescope) is not None)


def muscat_channel(header):
    """A MuSCAT camera's colour channel and whether this table lists the camera.

    LCO replaces MuSCAT cameras and gives the replacement a new epNN ID. Each MuSCAT filter sits in one
    channel, so on a camera the table has not caught up with, the filter names the channel.
    """
    site, camera, telescope = (str(header.get(key, "")).strip().lower() for key in ("SITEID", "INSTRUME", "TELID"))
    # Only the 2 m telescopes that carry a MuSCAT: an epNN ID anywhere else is not one of its cameras.
    if telescope != "2m0a" or site not in INSTRUMENTS["muscat_cameras"]:
        return None, False
    listed = INSTRUMENTS["muscat_cameras"][site].get(camera)
    if listed:
        return listed, True
    if not re.fullmatch(INSTRUMENTS["muscat_camera_pattern"], camera):
        return None, False
    plain = str(header.get("FILTER", "")).strip().removesuffix("*diffuser")
    return ((INSTRUMENTS["muscat_narrowband"].get(plain) or {}).get("channel")
            or {"gp": "g", "rp": "r", "ip": "i", "zs": "zs"}.get(plain)), False


def filter_profile(header):
    if str(header.get("ORIGIN", "")).strip().upper() != "LCOGT":
        return None
    code = str(header.get("FILTER", "")).strip()
    site, camera, telescope = (str(header.get(key, "")).strip().lower() for key in ("SITEID", "INSTRUME", "TELID"))
    # A listed camera stays strict: there, a filter from another channel is a contradiction.
    channel, _ = muscat_channel(header)
    # The pre-March-2021 OGG z-short camera is documented in the MuSCAT3
    # release notes. This identifies its passband, not an equipment profile.
    legacy_z = site == "ogg" and telescope == "2m0a" and camera == "ep01"
    narrow = INSTRUMENTS["muscat_narrowband"].get(code)
    if narrow:
        if narrow["channel"] != channel:
            return None
        return {"code": code, "name": code, "aliases": [code],
                "strict": True,
                "bounds_nm": [round(narrow["center_nm"] - narrow["width_nm"] / 2, 3),
                              round(narrow["center_nm"] + narrow["width_nm"] / 2, 3)],
                "source": INSTRUMENTS["narrowband_source"], "basis": "LCO MuSCAT documented center +/- half-width"}
    base = code
    if code.endswith("*diffuser"):
        base = code.removesuffix("*diffuser")
        if not (channel or legacy_z):
            return None
    canonical_code = next((item["code"] for item in CATALOG["filters"] if base in item["aliases"]), base)
    if channel or legacy_z:
        expected = {"g": "gp", "r": "rp", "i": "ip", "zs": "zs"}[channel or "zs"]
        if canonical_code != expected:
            return None
    qhy = is_qhy_camera(header)
    for item in CATALOG["filters"]:
        if item["code"] != canonical_code or item.get("families") and not (qhy and "qhy" in item["families"]):
            continue
        result = {**item, "aliases": list(dict.fromkeys([code, *item["aliases"]]))}
        if code != base:
            result["code"] = code
            result["basis"] += "; documented MuSCAT diffuser leaves the passband unchanged"
        return result
    return None


def filter_review_note(header):
    code = str(header.get("FILTER", "")).strip()
    return CATALOG["manual_elements"].get(code, "No verified passband for this LCO filter/instrument. Enter measured custom bounds.")
