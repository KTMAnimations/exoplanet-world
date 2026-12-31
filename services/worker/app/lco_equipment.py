"""lco equipment profiles from instrument docs"""
import math
import re
import json
import hashlib
from pathlib import Path

from .lco_filters import is_qhy_camera, muscat_channel

MUSCAT_SOURCE = "https://lco.global/observatory/instruments/muscat/"
SINISTRO_SOURCE = "https://lco.global/observatory/instruments/sinistro/"
PROFILES = json.loads(Path(__file__).with_name("lco-instruments.json").read_text())
MUSCAT = PROFILES["muscat_cameras"]


def equipment_label(identity):
    """fit aavso 45 character name limit"""
    if len(identity) <= 45:
        return identity
    digest = hashlib.sha256(identity.encode()).hexdigest()[:10]
    return identity[:34].rstrip() + " " + digest


def number(value, name, low, high):
    try:
        result = float(value)
    except (ValueError, TypeError):
        result = float("nan")
    if not math.isfinite(result) or not low <= result <= high:
        raise ValueError(
            f"The LCO observation has no verified {name}. No equipment was created or results submitted.")
    return result


def setup_from_metadata(metadata):
    header = metadata.get("lco", {})
    site, telescope, camera = (str(header.get(key, "")).strip().lower() for key in ("SITEID", "TELID", "INSTRUME"))
    if str(header.get("ORIGIN", "")).strip().upper() != "LCOGT" or not re.fullmatch(r"[a-z]{3}", site):
        raise ValueError("The LCO site could not be verified from the original FITS.")
    for key, name, low, high in (("latitude", "site latitude", -90, 90),
                                ("longitude", "site longitude", -180, 180),
                                ("elevation", "site elevation", -500, 10000)):
        number(metadata.get(key), name, low, high)
    channel, listed = muscat_channel(header)
    qhy = is_qhy_camera(header)
    if channel and telescope == "2m0a":
        family, aperture, width, height, pitch = "MuSCAT3" if site == "ogg" else "MuSCAT4", 2000, 2048, 2048, 13.5
        #replacement cameras described by instrument and channel
        detector = ("Sophia 2048BR" if channel == "zs" else "Pixis 2048B" if channel == "r" else "Pixis 2048_eX") if listed else None
        source = MUSCAT_SOURCE
        #derive focal length from pixel pitch
        expected_scale = .27
        model = f"Princeton Instruments {detector}" if detector else f"{family} {channel}-channel camera ({camera})"
    elif qhy:
        #nominal 0m4 ids kept after upgrade
        family, aperture, width, height, pitch, detector = "QHY600", 350, 9576, 6388, 3.76, "Sony IMX455"
        source, expected_scale, model = PROFILES["qhy_source"], .734, f"QHY600 CMOS ({detector})"
    elif re.fullmatch(PROFILES["sinistro_camera_pattern"], camera) and re.fullmatch(r"1m0[a-z]", telescope):
        family, aperture, width, height, pitch, detector = "Sinistro", 1000, 4096, 4096, 15, "Fairchild CCD486"
        source, expected_scale, model = SINISTRO_SOURCE, .389, f"Sinistro {detector} ({camera})"
    #sbig before the 0m4 qhy upgrade
    elif re.fullmatch(PROFILES["sbig_camera_pattern"], camera) and re.fullmatch(r"0m4[a-c]", telescope):
        family, aperture, width, height, pitch, detector = "SBIG STL-6303", 400, 3072, 2048, 9, None
        source, expected_scale, model = PROFILES["sbig_04m_source"], .571, f"SBIG STL-6303 ({camera})"
    #sbig before sinistro
    elif re.fullmatch(PROFILES["sbig_camera_pattern"], camera) and re.fullmatch(r"1m0[a-z]", telescope):
        family, aperture, width, height, pitch, detector = "SBIG", 1000, 4096, 4096, 9, None
        source, expected_scale, model = PROFILES["sbig_1m_source"], .232, f"SBIG 4K x 4K CCD ({camera})"
    #spectral before muscat
    elif re.fullmatch(PROFILES["spectral_camera_pattern"], camera) and telescope == "2m0a":
        family, aperture, width, height, pitch, detector = "Spectral", 2000, 4096, 4096, 15, None
        source, expected_scale, model = PROFILES["spectral_source"], .152, f"Spectral 4K x 4K CCD ({camera})"
    else:
        raise ValueError(
            f"LCO {site.upper()} {telescope} / {camera} has no verified equipment profile yet. Use the download package for manual submission.")
    try:
        bins = [int(value) for value in str(header.get("CCDSUM", "")).split()]
        if len(bins) != 2 or not all(1 <= value <= 4 for value in bins):
            raise ValueError()
    except ValueError:
        raise ValueError("The original LCO pixel binning could not be verified.") from None
    #square bins only for full detectors
    if bins[0] != bins[1]:
        raise ValueError("This LCO binning needs equipment review before submission.")
    bx, by = bins
    actual_width = number(metadata.get("width"), "image width", 1, width // bx)
    actual_height = number(metadata.get("height"), "image height", 1, height // by)
    scale = number(header.get("PIXSCALE"), "pixel scale", .01, 10)
    if not .95 <= scale / (expected_scale * bx) <= 1.05:
        raise ValueError("The LCO pixel scale disagrees with the documented instrument. Review its equipment before submission.")
    focal = round(206.264806247 * pitch * bx / scale)
    filter_name = str(metadata.get("filter") or header.get("FILTER") or "").strip()
    band = PROFILES["muscat_narrowband"].get(header.get("FILTER"))
    if band and band["channel"] != channel:
        raise ValueError("The LCO filter disagrees with the camera channel. Review its equipment before submission.")
    mode = str(header.get("CONFMODE", "")).strip()
    #legacy headers mark missing readout
    if mode.upper() == "N/A":
        mode = ""
    if not filter_name or not re.fullmatch(r"[\w '+.-]{1,80}", filter_name) or (mode and not re.fullmatch(r"[\w -]{1,40}", mode)):
        raise ValueError("The LCO filter or readout mode could not be verified.")
    replacement_note = (f"LCO publishes no detector model for {camera}: it took over this {family} channel, and its pixel size "
                        "follows from the instrument's fixed optics and the unchanged image scale; ") if channel and not qhy else ""
    identity = f"LCO {site.upper()} {telescope} {camera} {filter_name} {bx}x{by}" + (f" {mode}" if mode else "")
    equipment = equipment_label(identity)
    return {
        "site_name": f"LCO {site.upper()} {telescope}", "equipment_name": equipment,
        "latitude": str(metadata["latitude"]), "longitude": str(metadata["longitude"]), "altitude": str(metadata["elevation"]),
        "telescope": f"PlaneWave DeltaRho 350 (LCO {telescope})" if qhy else f"LCO {telescope} ({aperture / 1000:g} m)",
        "aperture": str(aperture), "focal_length": str(focal),
        #aavso caps camera model at 45
        "camera": model,
        "gain": str(number(header.get("GAIN"), "processed-image gain", .001, 1000)),
        "readout_noise": str(number(header.get("RDNOISE"), "read noise", 0, 1000)),
        "dark_current": "", "linearity": "", "width": str(width), "height": str(height),
        "pixel_width": str(pitch), "pixel_height": str(pitch), "filters": filter_name,
        "instrument": "lco", "source": source, "program": "Public LCO archival data; BANZAI calibration preserved",
        "extra_comments": (f"Full equipment name: {identity}; " if equipment != identity else "") +
                          f"FITS SITEID/TELID/INSTRUME: {site}/{telescope}/{camera}; {bx}x{by} binning; "
                          f"image {actual_width:g} x {actual_height:g}; readout {mode or 'not recorded'}; "
                          f"effective focal length derived from {pitch:g} micron pixels and FITS PIXSCALE {scale:g} arcsec/pixel; "
                          + (replacement_note if not qhy and channel and not detector else "") +
                          f"gain/read noise describe the BANZAI image, not raw detector counts. Specifications: {source}",
        #used when description exceeds comment limit
        "full_name": identity,
        "compact_comments": f"FITS {site}/{telescope}/{camera}; {bx}x{by} binning; image {actual_width:g} x {actual_height:g}; "
                            f"readout {mode or 'not recorded'}; focal length from {pitch:g} micron pixels and PIXSCALE {scale:g} arcsec/pixel; "
                            f"BANZAI gain/read noise. Specifications: {source}",
    }


def equipment_readiness(metadata):
    """flag hardware limits before reduction"""
    if metadata.get("instrument") != "lco":
        return None
    try:
        setup = setup_from_metadata({**metadata, "latitude": 0, "longitude": 0, "elevation": 0})
        return {"status": "automatic", "camera": setup["camera"]}
    except ValueError as error:
        reason = str(error).replace(" No equipment was created or results submitted.", "")
        reason = reason.replace(" Use the download package for manual submission.", "")
        return {"status": "manual", "message": reason + " Use the download package for manual AAVSO submission."}
