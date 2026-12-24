"""Reviewed SPECULOOS-South configurations from the ESO archive; unknown hardware fails closed.

Hardware: Delrez et al. (2018), Proc. SPIE 10700, 107001I, section 5.1
(https://arxiv.org/abs/1806.11205) and Murray et al. (2020), MNRAS 495, 2446,
Table 1 (https://arxiv.org/abs/2005.02423). Both give the camera as an Andor
iKon-L with a deep-depletion 2k x 2k e2v CCD of 13.5 micron pixels, usually read
at 1 MHz with a pre-amplifier setting that yields a gain of 1.04 e-/ADU and a read
noise of 6.2 e-. The FITS headers carry no gain, read noise or readout mode, so
those two values are the published nominal ones, not per-frame measurements.

The submission service loads this file by path: keep it free of package imports.
"""
from datetime import datetime
import math
import re

DELREZ_2018 = "https://arxiv.org/abs/1806.11205"
MURRAY_2020 = "https://arxiv.org/abs/2005.02423"
# EXOTIC 4.3.1's standard passbands, the same pinned table as the LCO profiles.
EXOTIC_FILTERS = "https://github.com/rzellem/EXOTIC/blob/9fcaed9e64f95a541aef374ec4aca575845a3158/exotic/api/filters.py"

SITE = {"name": "SPECULOOS-South Observatory (Paranal)", "latitude": -24.6161111111,
        "longitude": -70.3905555556, "elevation": 2482}
# ESO `instrument` -> FITS TELESCOP and the telescope's name.
TELESCOPES = {"SPECULOOS1": ("SPECULOOS-IO", "Io"), "SPECULOOS2": ("SPECULOOS-EUROPA", "Europa"),
              "SPECULOOS3": ("SPECULOOS-GANYMEDE", "Ganymede"), "SPECULOOS4": ("SPECULOOS-CALLISTO", "Callisto")}
# Delrez et al. (2018), Fig. 6 right: system efficiency through the I+z filter
# (filter x CCD QE x camera window x mirrors x extinction at airmass 1.5), as SVO
# tabulates it. The file's SHA-256 is fcb4d45bf38ed9259803707325f4b7e9c73818d1b7bbb6e4ceac991ef5e48853.
IZ_SOURCE = "http://svo2.cab.inta-csic.es/theory/fps/index.php?id=SPECULOOS/SPECULOOS_S.iz_old"
# The Astrodon Sloan filters are reported with EXOTIC's standard Sloan bands and
# AAVSO codes. "I+z", a long-pass exoplanet filter, has no standard band in EXOTIC
# or AAVSO: it is reported in EXOTIC's custom form (AAVSO N/A) with the half-maximum
# points of the curve above, 727.1 and 968.4 nm. Above ~800 nm the CCD sets the
# response, and the red edge falls where the curve is nearly flat, so it carries
# about 10 nm of uncertainty. The blue-blocking "Exo" filter has no reviewed curve.
FILTERS = {
    "g'": {"code": "SG", "name": "Sloan g", "bounds_nm": [402.5, 551.5]},
    "r'": {"code": "SR", "name": "Sloan r", "bounds_nm": [553.1, 693.1]},
    "i'": {"code": "SI", "name": "Sloan i", "bounds_nm": [697.5, 827.5]},
    "z'": {"code": "SZ", "name": "Sloan z", "bounds_nm": [841.2, 978.2]},
    "I+z": {"code": "N/A", "name": "SPECULOOS I+z", "bounds_nm": [727.1, 968.4], "source": IZ_SOURCE,
            "basis": "Half-maximum points of the SPECULOOS-South system efficiency through the I+z filter (Delrez et al. 2018)",
            "equipment": "I+z", "filters": "Astrodon I+z"},
}
FILTER_ERROR = "This SPECULOOS filter is not verified yet."

# Raw frames are 2048 x 2088: rows 1-20 and 2069-2088 (FITS, 1-based) are
# overscan at the bias level. Column 1 is kept: it reads about 12% of the flat
# response in both twilight flats and science frames and the bias level in
# biases, so it is a weakly responding imaging column that the flat corrects,
# not overscan. Removing it would also break the square 2048 x 2048 geometry.
RAW_SHAPE = (2048, 2088)          # (NAXIS1, NAXIS2)
TRIMMED_SHAPE = (2048, 2048)
OVERSCAN_ROWS = 20
RAW_SECTION = "[1:2048,21:2068]"  # Raw pixels kept in a stored frame (FITS section).
PIXEL_UM = 13.5

ROLES = {"science": ("SCIENCE", "OBJECT"), "bias": ("CALIB", "BIAS"), "dark": ("CALIB", "DARK"), "flat": ("CALIB", "FLAT")}
PROGRAMME = re.compile(r"\d{2,4}\.[A-Z0-9]{1,5}(?:-\d{4}(?:\([A-Z]\))?|\.\d{3})")
KEYS = ("TELESCOP", "INSTRUME", "ORIGIN", "OBSERVAT", "OBJECT", "IMAGETYP", "DATE-OBS", "TIMESYS", "EXPTIME",
        "FILTER", "BITPIX", "NAXIS", "NAXIS1", "NAXIS2", "XBINNING", "YBINNING", "XORGSUBF", "YORGSUBF",
        "XPIXSZ", "YPIXSZ", "FOCALLEN", "APTDIA", "CCD-TEMP", "SET-TEMP", "LAT-OBS", "LONG-OBS", "ALT-OBS",
        "AIRMASS", "JD", "BJD-OBS", "MJD-OBS", "ARCFILE", "RAWSEC", "ESO OBS PROG ID", "ESO DPR CATG", "ESO DPR TYPE")


def observing_site():
    return dict(SITE)


def _text(header, key):
    value = header.get(key)
    return "" if value is None else str(value).strip()


def is_speculoos(header):
    instrument = _text(header, "INSTRUME").upper()
    return instrument in TELESCOPES and _text(header, "TELESCOP").upper() == TELESCOPES[instrument][0]


def listing_filter_error(band):
    return None if str(band).strip() in FILTERS else FILTER_ERROR


def filter_profile(header):
    if not is_speculoos(header):
        return None
    band = _text(header, "FILTER")
    if band not in FILTERS:
        return None
    entry = FILTERS[band]
    custom = entry["code"] == "N/A"
    return {"source": EXOTIC_FILTERS, "basis": f"EXOTIC 4.3.1 standard passband for the SPECULOOS Astrodon Sloan {band} filter",
            "equipment": entry["code"], "filters": f"Sloan {band}", **entry, "bounds_nm": list(entry["bounds_nm"]),
            "archive_filter": band, "custom": custom, "aliases": [band, entry["name"]] + ([] if custom else [entry["code"]])}


def number(header, key, low, high):
    try:
        value = header[key]
        if isinstance(value, bool):
            raise ValueError()
        value = float(value)
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError()
        return value
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"SPECULOOS {key} needs verification.") from None


def observed_at(header):
    """Exposure start from DATE-OBS, which SPECULOOS records in UTC."""
    if _text(header, "TIMESYS").upper() != "UTC":
        raise ValueError("SPECULOOS exposure time system needs verification.")
    text = _text(header, "DATE-OBS")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?", text):
        raise ValueError("SPECULOOS DATE-OBS needs verification.")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("SPECULOOS DATE-OBS needs verification.") from None


def validate_header(header, role="science"):
    """Accept original (2048 x 2088) and trimmed (2048 x 2048) SPECULOOS frames only."""
    if role not in ROLES:
        raise ValueError("Unknown SPECULOOS frame role.")
    if not is_speculoos(header):
        raise ValueError("This SPECULOOS telescope or camera is not verified yet.")
    shape = (header.get("NAXIS1"), header.get("NAXIS2"))
    if (header.get("NAXIS", 2) != 2 or header.get("BITPIX") != 16 or shape not in (RAW_SHAPE, TRIMMED_SHAPE)
            or shape == TRIMMED_SHAPE and _text(header, "RAWSEC") != RAW_SECTION
            or shape == RAW_SHAPE and "RAWSEC" in header):
        raise ValueError("This SPECULOOS image geometry is not verified yet.")
    if (number(header, "XBINNING", 1, 1), number(header, "YBINNING", 1, 1)) != (1, 1):
        raise ValueError("This SPECULOOS image geometry is not verified yet.")
    for key in ("XORGSUBF", "YORGSUBF"):
        if key in header:
            number(header, key, 0, 0)
    for key in ("XPIXSZ", "YPIXSZ"):
        if abs(number(header, key, 1, 100) - PIXEL_UM) > 1e-6:
            raise ValueError("This SPECULOOS detector is not verified yet.")
    category, kind = ROLES[role]
    if _text(header, "ESO DPR CATG").upper() != category or (role != "science" and _text(header, "ESO DPR TYPE").upper() != kind):
        raise ValueError(f"This SPECULOOS frame is not a {role} frame.")
    exposure = number(header, "EXPTIME", 0, 3600)
    if (role == "bias") != (exposure == 0):
        raise ValueError("SPECULOOS EXPTIME needs verification.")
    observed_at(header)
    if role == "science" and _text(header, "FILTER") not in FILTERS:
        raise ValueError(FILTER_ERROR)
    if role == "flat" and not _text(header, "FILTER"):
        raise ValueError("SPECULOOS flat filter needs verification.")


def programme(value):
    value = str(value or "").strip()
    if not PROGRAMME.fullmatch(value):
        raise ValueError("The ESO programme identifier needs verification.")
    return value


def acknowledgement(prog_id):
    return f"Based on observations collected at the European Southern Observatory under ESO programme {programme(prog_id)}."


def metadata(header):
    if not is_speculoos(header):
        return {}
    return {"instrument": "eso", "eso": {key: header[key] for key in KEYS if key in header}}


def validate_selection(header, selection):
    validate_header(header)
    profile = filter_profile(header)
    if selection.pixel_binning != "1x1":
        raise ValueError("Use the original SPECULOOS pixel binning.")
    actual = (selection.filter_min_nm, selection.filter_max_nm)
    if selection.filter_name != profile["name"] or any(a is None or abs(a - b) > .001 for a, b in zip(actual, profile["bounds_nm"])):
        raise ValueError("Use the verified SPECULOOS filter and wavelength bounds.")
    for value, key in ((selection.latitude, "latitude"), (selection.longitude, "longitude"), (selection.elevation, "elevation")):
        if value is None or not math.isfinite(value) or abs(value - SITE[key]) > .001:
            raise ValueError("Use the verified SPECULOOS-South observing site.")


def equipment_from_metadata(setup):
    header = setup.get("eso", {})
    validate_header(header)
    for key in ("latitude", "longitude", "elevation"):
        if abs(number(setup, key, -500, 10000) - SITE[key]) > .001:
            raise ValueError("Use the verified SPECULOOS-South observing site.")
    instrument = _text(header, "INSTRUME").upper()
    name = TELESCOPES[instrument][1]
    profile = filter_profile(header)
    # One AAVSO equipment record per telescope and filter. The ESO programme is
    # credited in each observation's notes, not in the shared equipment record.
    equipment = f"SPECULOOS-South {name} {profile['equipment']}"
    return {"instrument": "eso", "site_name": SITE["name"], "equipment_name": equipment,
            "latitude": str(setup["latitude"]), "longitude": str(setup["longitude"]), "altitude": str(setup["elevation"]),
            "telescope": f"SPECULOOS-South {name}", "aperture": "1000", "focal_length": "8000",
            "camera": "Andor iKon-L 936", "gain": "1.04", "readout_noise": "6.2",
            "dark_current": "", "linearity": "", "width": str(TRIMMED_SHAPE[0]), "height": str(TRIMMED_SHAPE[1]),
            "pixel_width": "13.5", "pixel_height": "13.5", "filters": profile["filters"], "source": MURRAY_2020,
            "program": "Public ESO archive data; calibrated with the archive's bias, dark and flat frames",
            "extra_comments": (f"{instrument}; deep-depletion e2v CCD; gain 1.04 e-/ADU and read noise 6.2 e- are the "
                               f"published 1 MHz values (Delrez et al. 2018; Murray et al. 2020), not FITS values; "
                               f"overscan rows removed, pixels unchanged.")}
