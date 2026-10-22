"""Export instrument identity from the original FITS, including older results."""
import json
from pathlib import Path

PROFILES = json.loads(Path(__file__).with_name("lco-instruments.json").read_text())

LCO_KEYS = ("ORIGIN", "SITEID", "SITE", "ENCID", "TELID", "TELESCOP", "INSTRUME", "DETECTOR",
            "DATE-OBS", "FILTER", "CCDSUM", "PIXSCALE", "GAIN", "RDNOISE", "CONFMODE",
            "RLEVEL", "PIPEVER", "EXPTIME", "REQTIME", "TIMESYS", "TIMEPIXR", "DATE-AVG",
            "BUNIT", "SATURATE", "DATASEC", "DETSEC", "CCDSEC", "L1IDBIAS", "L1IDDARK", "L1IDFLAT")


def lco_metadata(header):
    if str(header.get("ORIGIN", "")).upper() != "LCOGT":
        return {}
    return {"instrument": "lco", "lco": {key: header[key] for key in LCO_KEYS if key in header}}


def muscat_bandpass(header):
    if str(header.get("ORIGIN", "")).upper() != "LCOGT" or header.get("TELID") != "2m0a":
        return None
    site, camera = (str(header.get(key, "")).lower() for key in ("SITEID", "INSTRUME"))
    channel = PROFILES["muscat_cameras"].get(site, {}).get(camera)
    band = PROFILES["muscat_narrowband"].get(header.get("FILTER"))
    if not band or band["channel"] != channel:
        return None
    return (round(band["center_nm"] - band["width_nm"] / 2, 3),
            round(band["center_nm"] + band["width_nm"] / 2, 3))


def refresh_lco_setup(root: Path) -> dict:
    # Read only the original header of a retained frame. This never re-inspects,
    # restages or reduces the night, and never changes a completed job's state.
    from .inspector import _image_header
    setup_path = root / "observing-setup.json"
    setup = json.loads(setup_path.read_text())
    retention = root / "submitted-input-retention.json"
    expired = root / "input-retention.json"
    if (retention.is_file() and json.loads(retention.read_text()).get("completed_at")
            or expired.is_file() and json.loads(expired.read_text()).get("expired_at")):
        # Verified headers were saved before expiring submitted FITS. Reuse them
        # for resubmission after an AAVSO removal, without requiring raw images.
        if setup.get("instrument") != "lco" or not setup.get("lco"):
            raise ValueError("The saved LCO instrument identity is unavailable.")
        return setup
    selection = json.loads((root / "reduction-selection.json").read_text())
    relative = selection["staged_frames"][0]["source"]
    dataset = (root / "dataset").resolve()
    image = dataset / relative
    if image.is_symlink() or not image.resolve().is_relative_to(dataset):
        raise ValueError("The original observation path could not be verified.")
    details = lco_metadata(_image_header(image))
    if not details:
        raise ValueError("The original FITS does not identify an LCO instrument.")
    setup.update(details)
    temporary = setup_path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(setup, indent=2), encoding="utf-8")
    temporary.replace(setup_path)
    return setup
