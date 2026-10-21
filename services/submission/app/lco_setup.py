"""LCO equipment profiles verified against instrument documents, never defaults.

MuSCAT camera IDs: LCO release notes 1.3 (2021-04-19) and 1.1 (2024-01-29).
Detector geometry/pitch: Lister et al. 2024, PSJ 5:127, section 2.
https://doi.org/10.3847/PSJ/ad4345
Sinistro IDs/geometry: https://lco.global/observatory/instruments/sinistro/
"""
import math
import re
import json
import hashlib
from pathlib import Path

from .automation import SubmissionError
from .models import SubmissionStatus

MUSCAT_SOURCE = "https://lco.global/observatory/instruments/muscat/"
SINISTRO_SOURCE = "https://lco.global/observatory/instruments/sinistro/"
PROFILES = json.loads(Path(__file__).with_name("lco-instruments.json").read_text())
MUSCAT = PROFILES["muscat_cameras"]
SINISTRO_IDS = {"fa12", "fa19", "fa14", "fa01", "fa06", "fa15", "fa04", "fa03", "fa16", "fa08", "fa05", "fa20"}


def equipment_label(identity):
    """Fit AAVSO's 45-character name field without merging configurations."""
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
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH,
                              f"The LCO observation has no verified {name}. No equipment was created or results submitted.")
    return result


def setup_from_metadata(metadata):
    header = metadata.get("lco", {})
    site, telescope, camera = (str(header.get(key, "")).lower() for key in ("SITEID", "TELID", "INSTRUME"))
    if header.get("ORIGIN") != "LCOGT" or not re.fullmatch(r"[a-z]{3}", site):
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "The LCO site could not be verified from the original FITS.")
    channel = MUSCAT.get(site, {}).get(camera)
    qhy = camera in PROFILES["qhy_cameras"].get(site, []) and re.fullmatch(r"0m4[a-c]", telescope) is not None
    if channel and telescope == "2m0a":
        family, aperture, width, height, pitch = "MuSCAT3" if site == "ogg" else "MuSCAT4", 2000, 2048, 2048, 13.5
        detector = "Sophia 2048BR" if channel == "zs" else "Pixis 2048B" if channel == "r" else "Pixis 2048_eX"
        source = MUSCAT_SOURCE
        # The imager's reducer changes the effective focal length. Derive it
        # from documented physical pixel pitch and the original nominal scale,
        # including binning. Do not use CCDXPIXE (2048 m in real MuSCAT files).
        expected_scale = .27
    elif qhy:
        # The nominal 0m4 IDs were retained after the 350 mm DeltaRho upgrade.
        # LCO's Haleakala QHY prototype was already in service in June 2022.
        family, aperture, width, height, pitch, detector = "QHY600", 350, 9576, 6388, 3.76, "Sony IMX455"
        source, expected_scale = PROFILES["qhy_source"], .734
    elif camera in SINISTRO_IDS and re.fullmatch(r"1m0[a-z]", telescope):
        family, aperture, width, height, pitch, detector = "Sinistro", 1000, 4096, 4096, 15, "Fairchild CCD486"
        source, expected_scale = SINISTRO_SOURCE, .389
    else:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH,
                              f"LCO {site.upper()} {telescope} / {camera} has no verified equipment profile yet. Use the download package for manual submission.")
    try:
        bins = [int(value) for value in str(header.get("CCDSUM", "")).split()]
        if len(bins) != 2 or not all(1 <= value <= 4 for value in bins):
            raise ValueError()
    except ValueError:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "The original LCO pixel binning could not be verified.") from None
    # These profiles have square on-chip bins. Avoid attributing an asymmetric
    # or cropped/resampled product to an ordinary full detector configuration.
    if bins[0] != bins[1]:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "This LCO binning needs equipment review before submission.")
    bx, by = bins
    actual_width = number(metadata.get("width"), "image width", 1, width // bx)
    actual_height = number(metadata.get("height"), "image height", 1, height // by)
    scale = number(header.get("PIXSCALE"), "pixel scale", .01, 10)
    if not .95 <= scale / (expected_scale * bx) <= 1.05:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "The LCO pixel scale disagrees with the documented instrument. Review its equipment before submission.")
    focal = round(206.264806247 * pitch * bx / scale)
    filter_name = str(metadata.get("filter") or header.get("FILTER") or "").strip()
    band = PROFILES["muscat_narrowband"].get(header.get("FILTER"))
    if band and band["channel"] != channel:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "The LCO filter disagrees with the camera channel. Review its equipment before submission.")
    mode = str(header.get("CONFMODE", "")).strip()
    if not filter_name or not re.fullmatch(r"[\w '+.-]{1,80}", filter_name) or (mode and not re.fullmatch(r"[\w -]{1,40}", mode)):
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH, "The LCO filter or readout mode could not be verified.")
    identity = f"LCO {site.upper()} {telescope} {camera} {filter_name} {bx}x{by}" + (f" {mode}" if mode else "")
    equipment = equipment_label(identity)
    return {
        "site_name": f"LCO {site.upper()} {telescope}", "equipment_name": equipment,
        "latitude": str(metadata["latitude"]), "longitude": str(metadata["longitude"]), "altitude": str(metadata["elevation"]),
        "telescope": f"PlaneWave DeltaRho 350 (LCO {telescope})" if qhy else f"LCO {telescope} ({aperture / 1000:g} m)",
        "aperture": str(aperture), "focal_length": str(focal),
        # AAVSO enforces a 45-character camera model limit on the server.
        # The instrument ID already appears in the equipment name and FITS notes.
        "camera": f"QHY600 CMOS ({detector})" if qhy else f"Princeton Instruments {detector}" if channel else f"Sinistro {detector} ({camera})",
        "gain": str(number(header.get("GAIN"), "processed-image gain", .001, 1000)),
        "readout_noise": str(number(header.get("RDNOISE"), "read noise", 0, 1000)),
        "dark_current": "", "linearity": "", "width": str(width), "height": str(height),
        "pixel_width": str(pitch), "pixel_height": str(pitch), "filters": filter_name,
        "instrument": "lco", "source": source, "program": "Public LCO archival data; BANZAI calibration preserved",
        "extra_comments": (f"Full equipment name: {identity}; " if equipment != identity else "") +
                          f"FITS SITEID/TELID/INSTRUME: {site}/{telescope}/{camera}; {bx}x{by} binning; "
                          f"image {actual_width:g} x {actual_height:g}; readout {mode or 'not recorded'}; "
                          f"effective focal length derived from {pitch:g} micron pixels and FITS PIXSCALE {scale:g} arcsec/pixel; "
                          f"gain/read noise describe the BANZAI image, not raw detector counts. Specifications: {source}",
    }


def validate_report(metadata, report):
    """Do not publish a known camera/filter with a different fitted passband."""
    header = metadata.get("lco", {})
    site, camera = (str(header.get(key, "")).lower() for key in ("SITEID", "INSTRUME"))
    band = PROFILES["muscat_narrowband"].get(header.get("FILTER"))
    if not band or band["channel"] != MUSCAT.get(site, {}).get(camera):
        return
    expected = (band["center_nm"] - band["width_nm"] / 2, band["center_nm"] + band["width_nm"] / 2)
    try:
        line = next(line for line in report.read_text(encoding="utf-8-sig").splitlines() if line.startswith("#FILTER-XC="))
        values = json.loads(line.split("=", 1)[1])["fwhm"]
        bounds = [float(value["value"]) for value in values if value["units"] == "nm"]
        correct = len(bounds) == 2 and all(math.isfinite(value) and abs(value - want) <= .1 for value, want in zip(bounds, expected))
    except (StopIteration, KeyError, TypeError, ValueError):
        correct = False
    if not correct:
        raise SubmissionError(SubmissionStatus.SETUP_MISMATCH,
                              f"This MuSCAT {header['FILTER']} reduction used different wavelength bounds. "
                              f"LCO documents {expected[0]:g}–{expected[1]:g} nm. Review the filter and refit before submitting; no results were uploaded.")
