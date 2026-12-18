"""Reviewed NOIRLab Astro Data Archive cameras; unknown layouts and passbands fail closed.

Raw frames from three imagers. Each readout layout below was checked against the
row and column medians of real archive bias, flat and science frames; the
header sections are not trusted on their own (SOI's DATASEC is off by one to
three columns and its first row reads zero).

Archive and acknowledgement: https://astroarchive.noirlab.edu/about/
CTIO site (30°10'11"S 70°48'23"W, 2,207 m): https://noirlab.edu/public/about/contacts/cerro-tololo/
  WGS-84 position of the Blanco dome: Mamajek (2012), https://arxiv.org/abs/1210.1616
SOAR site (geodetic −30°14'16.41", −70°44'01.11", elevation 2713 m):
  https://noirlab.edu/science/programs/ctio/telescopes/soar-telescope/about/location
CTIO 0.9 m Tek2K: f/13.5, 2048x2046, 0.401"/pixel: https://noirlab.edu/science/programs/ctio/instruments/Tek2K
Y4KCam: STA 4064x4064, 15 µm pixels, 0.289"/pixel, gain 1.44 e-/ADU, 7 e- read noise, four amplifiers:
  Carraro et al. (2010), https://arxiv.org/abs/1006.1277
  Filters (Kitt Peak B, V, Rc, Ic; SDSS ugriz): https://www.astronomy.ohio-state.edu/Y4KCam/filters.html
SOI: two E2V 2048x4096 CCDs, 15 µm pixels (FITS PIXSIZE1), 0.077"/pixel (FITS PIXSCAL1).
Passband bounds: EXOTIC 4.3.1's FWHM table for the AAVSO bands (exotic/api/filters.py),
  which cites https://www.aavso.org/filters
"""
import math
import re

ARCHIVE = "https://astroarchive.noirlab.edu/"
ACKNOWLEDGEMENT_SOURCE = "https://astroarchive.noirlab.edu/about/"
# Quoted exactly from the Acknowledgment section of ACKNOWLEDGEMENT_SOURCE.
ACKNOWLEDGEMENT = ("This research uses services or data provided by the Astro Data Archive at NSF's NOIRLab. "
                   "NOIRLab is operated by the Association of Universities for Research in Astronomy (AURA), Inc. "
                   "under a cooperative agreement with the National Science Foundation.")
CTIO_SOURCE = "https://noirlab.edu/public/about/contacts/cerro-tololo/"
SOAR_SOURCE = "https://noirlab.edu/science/programs/ctio/telescopes/soar-telescope/about/location"
TEK2K_SOURCE = "https://noirlab.edu/science/programs/ctio/instruments/Tek2K"
Y4KCAM_SOURCE = "https://arxiv.org/abs/1006.1277"
Y4KCAM_FILTERS = "https://www.astronomy.ohio-state.edu/Y4KCam/filters.html"

SITES = {
    "CTIO": {"name": "Cerro Tololo (CTIO)", "latitude": -30.1697, "longitude": -70.8065, "elevation": 2207, "source": CTIO_SOURCE},
    "Cerro Pachón": {"name": "Cerro Pachón (SOAR)", "latitude": -30.2379, "longitude": -70.7336, "elevation": 2713, "source": SOAR_SOURCE},
}

# Archive (telescope, instrument) -> reviewed profile. The archive's DTTELESC/DTINSTRU
# identify the camera; TELESCOP/INSTRUME, when written, must agree. The values
# listed are every variant in the archive's indexed object frames (2003-2026).
PROFILES = {
    ("ct09m", "ccd_imager"): {
        "id": "ct09m", "telescope": "CTIO 0.9 m", "site": "CTIO", "aperture": 900, "camera": "Tek2K",
        "camera_model": "CFCCD Tek2K", "TELESCOP": ("CTIO 0.9 meter telescope",), "INSTRUME": "cfccd",
        "pixel_um": 24, "pixel_scale": .401, "detector": (2048, 2046), "source": TEK2K_SOURCE,
        # FITS GTGAIN21/GTRON21: the same in every archived single-amplifier frame, 2016-2023.
        "gain": 3.0, "read_noise": 12.0},
    ("ct1m", "y4kcam"): {
        "id": "ct1m", "telescope": "CTIO 1.0 m", "site": "CTIO", "aperture": 1000, "camera": "Y4KCam",
        "camera_model": "Y4KCam STA 4064x4064", "TELESCOP": ("ct1m",), "INSTRUME": "Y4KCam",
        "pixel_um": 15, "pixel_scale": .289, "gain": 1.44, "read_noise": 7, "detector": (4064, 4064),
        "source": Y4KCAM_SOURCE},
    ("soar", "soi"): {
        "id": "soar", "telescope": "SOAR 4.1 m", "site": "Cerro Pachón", "aperture": 4100, "camera": "SOI",
        "camera_model": "SOI 2x E2V 2048x4096", "TELESCOP": ("SOAR 4.1m", "SOAR telescope"), "INSTRUME": "SOI",
        "pixel_um": 15, "pixel_scale": .077, "detector": (4096, 4096), "source": ARCHIVE},
}

# AAVSO code -> EXOTIC filter name (both accepted together by AAVSO; see aavso_filters.ACCEPTED).
BANDS = {"B": "Johnson B", "V": "Johnson V", "R": "Cousins R", "I": "Cousins I",
         "SG": "Sloan g", "SR": "Sloan r", "SI": "Sloan i", "SZ": "Sloan z"}
# EXOTIC 4.3.1 FWHM bounds (nm) for the same names; Exosite accepts them with the AAVSO code.
BOUNDS = {"B": (391.6, 480.6), "V": (502.8, 586.8), "R": (561.7, 719.7), "I": (721.0, 875.0),
          "SG": (402.5, 551.5), "SR": (553.1, 693.1), "SI": (697.5, 827.5), "SZ": (841.2, 978.2)}
BOUNDS_SOURCE = "https://www.aavso.org/filters"
FILTER_ERROR = "This NOIRLab filter is not verified yet."
GEOMETRY_ERROR = "This NOIRLab image geometry is not verified yet."

# CTIO 0.9 m: wheel 1 holds the open diaphragm, or a colour-balance glass used only
# for dome flats. Wheel 2 holds the Tek #2 UBVRI set; the short code must agree with
# the descriptive FNAME2 when the archive recorded it.
CT09M_BANDS = {"b": ("B", "BTek2"), "nv": ("V", "VTek2"), "ov": ("V", "OldV"), "r": ("R", "RTek2"), "i": ("I", "I-KC31")}
# Y4KCam FILTERID labels as written, case-sensitive: lower-case "b" and "y" are
# Strömgren filters in the same wheel. Kitt Peak B, V, Rc, Ic per Y4KCAM_FILTERS;
# the borrowed SOAR Bessell I realises Cousins I.
Y4KCAM_BANDS = {"B": "B", "V": "V", "R": "R", "I": "I", "I bessell Soar": "I",
                "g sloan": "SG", "sdss-g": "SG", "r sloan": "SR", "sdss-r": "SR",
                "i sloan": "SI", "sdss-i": "SI", "sloan z": "SZ", "sdss-z": "SZ"}
SOI_BANDS = {**{f"{b} Bessell": b for b in "BVRI"}, **{f"{b} SDSS": "S" + b.upper() for b in "griz"}}


# Verified readout layouts. Each piece is (HDU index, source rows/columns as
# zero-based half-open [y0, y1, x0, x1], destination (row, column), the same
# amplifier's overscan [y0, y1, x0, x1]). Overscan is never subtracted: it only
# checks that a bias or flat frame really is one. `headers` must match exactly.
_SOI_563 = {1: ("im1", "[28:539,1:2048]", "[543:562,1:2048]", "[1:1024,1:4096]"),
            2: ("im2", "[24:535,1:2048]", "[1:20,1:2048]", "[1025:2048,1:4096]"),
            3: ("im3", "[28:539,1:2048]", "[543:562,1:2048]", "[2049:3072,1:4096]"),
            4: ("im4", "[24:535,1:2048]", "[1:20,1:2048]", "[3073:4096,1:4096]")}
_SOI_568 = {1: ("im1", "[26:537,1:2048]", "[538:568,1:2048]", "[1:1024,1:4096]"),
            2: ("im2", "[32:543,1:2048]", "[1:31,1:2048]", "[1025:2048,1:4096]"),
            3: ("im3", "[26:537,1:2048]", "[538:568,1:2048]", "[2049:3072,1:4096]"),
            4: ("im4", "[32:543,1:2048]", "[1:31,1:2048]", "[3073:4096,1:4096]")}
SOI_NOTE = ("two CCDs read by four amplifiers, each trimmed to its light-sensitive columns (measured on flats; "
            "FITS DATASEC is offset) and from row 21 (row 1 reads zero and the bias level climbs over the next rows) "
            "and placed by DETSEC; the gap of about 7.8 arcsec between the CCDs is not represented, so the two halves abut.")
LAYOUTS = {
    "ct09m-roi1024": {
        "profile": "ct09m", "ccdsum": "1 1", "shape": (1023, 1024), "hdus": 2,
        "headers": {1: {"NAXIS1": 1074, "NAXIS2": 1024, "CCDSUM": "1 1", "AMPLIST": "21",
                        "TRIMSEC": "[1:1024,1:1024]", "BIASSEC": "[1035:1074,1:1024]"}},
        "pieces": [(1, (0, 1023, 0, 1024), (0, 0), (0, 1023, 1040, 1074))],
        "note": "single-amplifier 1024 x 1024 region; overscan columns 1025-1074 and row 1024, "
                "which collects charge from the unread rows, removed."},
    "y4kcam-2x2": {
        "profile": "ct1m", "ccdsum": "2 2", "shape": (2032, 2028), "hdus": 2,
        "headers": {1: {"NAXIS1": 2072, "NAXIS2": 2072, "CCDSUM": "2 2"}},
        "pieces": [(1, (0, 1016, 3, 1017), (0, 0), (0, 1016, 1020, 1036)),
                   (1, (0, 1016, 1055, 2069), (0, 1014), (0, 1016, 1036, 1050)),
                   (1, (1056, 2072, 3, 1017), (1016, 0), (1056, 2072, 1020, 1036)),
                   (1, (1056, 2072, 1055, 2069), (1016, 1014), (1056, 2072, 1036, 1050))],
        "note": "four amplifiers; the central overscan rows and columns, each amplifier's three outer columns "
                "(prescan bias level; saturated or half response in flats) and the column it shares with the overscan "
                "removed; quadrants abut as on the CCD."},
    "y4kcam-1x1": {
        "profile": "ct1m", "ccdsum": "1 1", "shape": (4064, 4058), "hdus": 2,
        "headers": {1: {"NAXIS1": 4104, "NAXIS2": 4104, "CCDSUM": "1 1"}},
        "pieces": [(1, (0, 2032, 3, 2032), (0, 0), (0, 2032, 2036, 2052)),
                   (1, (0, 2032, 2072, 4101), (0, 2029), (0, 2032, 2052, 2068)),
                   (1, (2072, 4104, 3, 2032), (2032, 0), (2072, 4104, 2036, 2052)),
                   (1, (2072, 4104, 2072, 4101), (2032, 2029), (2072, 4104, 2052, 2068))],
        "note": "four amplifiers; the central overscan rows and columns and each amplifier's three outer columns "
                "(their own bias level; anomalous or reduced response in flats) removed; quadrants abut as on the CCD."},
    "soi-563": {
        "profile": "soar", "ccdsum": "2 2", "shape": (2028, 2048), "hdus": 5,
        "headers": {index: {"EXTNAME": name, "NAXIS1": 563, "NAXIS2": 2048, "CCDSUM": "2 2", "DATASEC": data,
                            "BIASSEC": bias, "DETSEC": detector} for index, (name, data, bias, detector) in _SOI_563.items()},
        "pieces": [(1, (20, 2048, 28, 540), (0, 0), (20, 2048, 545, 562)),
                   (2, (20, 2048, 23, 535), (0, 512), (20, 2048, 0, 18)),
                   (3, (20, 2048, 28, 540), (0, 1024), (20, 2048, 545, 562)),
                   (4, (20, 2048, 23, 535), (0, 1536), (20, 2048, 0, 18))],
        "note": SOI_NOTE},
    "soi-568": {
        "profile": "soar", "ccdsum": "2 2", "shape": (2028, 2048), "hdus": 5,
        "headers": {index: {"EXTNAME": name, "NAXIS1": 568, "NAXIS2": 2048, "CCDSUM": "2 2", "DATASEC": data,
                            "BIASSEC": bias, "DETSEC": detector} for index, (name, data, bias, detector) in _SOI_568.items()},
        "pieces": [(index, (20, 2048, 28, 540), (0, 512 * (index - 1)), (20, 2048, 546, 568) if index % 2 else (20, 2048, 0, 20))
                   for index in (1, 2, 3, 4)],
        "note": SOI_NOTE},
}


def text(value):
    return re.sub(r"\s+", " ", str(value)).strip() if value is not None else ""


def layout_for(headers):
    """The verified layout id for original archive HDU headers (a list), or None."""
    profile = profile_for({**headers[0], **(headers[1] if len(headers) > 1 else {})})
    for key, layout in LAYOUTS.items():
        if (profile is not None and layout["profile"] == profile["id"] and len(headers) == layout["hdus"]
                and all(text(headers[index].get(name)) == text(value)
                        for index, expected in layout["headers"].items() for name, value in expected.items())):
            if layout["profile"] == "ct1m" and not text(headers[1].get("CLIENTRC", "osu4k_4amp.icf")).endswith("osu4k_4amp.icf"):
                continue
            return key
    return None


def row_layout(row):
    """The layout an archive search row identifies on its own, '' when only a header can tell, or None."""
    profile = profile_for(row)
    if profile is None:
        return None
    if profile["id"] == "soar":
        return ""  # SOI geometry lives in the extension headers, which the archive does not index.
    candidates = [key for key, layout in LAYOUTS.items() if layout["profile"] == profile["id"] and all(
        text(row.get(name)) == text(value) for name, value in layout["headers"][1].items())]
    return candidates[0] if len(candidates) == 1 else None


def profile_for(header):
    """The reviewed profile for an archive row or FITS header, or None."""
    archive = (text(header.get("DTTELESC") or header.get("telescope")).lower(),
               text(header.get("DTINSTRU") or header.get("instrument")).lower())
    profile = PROFILES.get(archive)
    if (profile and text(header.get("TELESCOP")) in ("", *profile["TELESCOP"])
            and text(header.get("INSTRUME")).lower() in ("", profile["INSTRUME"].lower())):
        return profile
    return None


def band(header, role="science"):
    """AAVSO filter code for a reviewed passband, or None. Works on archive rows and FITS headers."""
    profile = profile_for(header)
    if profile is None:
        return None
    if profile["id"] == "ct09m":
        first, second = text(header.get("FILTER1")), text(header.get("FILTER2"))
        if not first and not second and text(header.get("FILTERS")).count(" ") == 1:
            first, second = text(header["FILTERS"]).split(" ")
        if first.lower() != "dia" and not (role == "flat" and first.lower() == "cb"):
            return None
        code, name = CT09M_BANDS.get(second.lower(), (None, None))
        recorded = text(header.get("FNAME2"))
        return code if code and recorded in ("", name) else None
    if profile["id"] == "ct1m":
        return Y4KCAM_BANDS.get(text(header.get("FILTERID")))
    wheels = [text(header.get(key)) for key in ("FILTER1", "FILTER2")]
    used = [re.sub(r"^s\d{4} ", "", wheel) for wheel in wheels if wheel and not re.fullmatch(r"s\d{4} Open", wheel)]
    if len(used) != 1 or not all(re.fullmatch(r"s\d{4} .+", wheel) for wheel in wheels):
        return None
    return SOI_BANDS.get(used[0])


def filter_label(header):
    """The archive's own filter wording, for display and provenance."""
    wheels = [text(header.get(key)) for key in ("FILTER1", "FILTER2")]
    if all(re.fullmatch(r"s\d{4} .+", wheel) for wheel in wheels):  # SOI: name the wheel in use.
        return " + ".join(wheel for wheel in wheels if not re.fullmatch(r"s\d{4} Open", wheel)) or "Open"
    for key in ("FILTERID", "FILTERS", "FILTER2", "FILTER1", "ifilter"):
        if text(header.get(key)):
            return text(header[key])
    return ""


def airmass(header):
    """AIRMASS, else Y4KCam's SECZ; None when absent or physically impossible (2009 0.9 m frames say 0.033)."""
    for key in ("AIRMASS", "SECZ"):
        try:
            value = float(header.get(key))
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and 1 <= value <= 10:
            return value
    return None


def number(header, key, low, high):
    try:
        value = header[key]
        if isinstance(value, bool) or not math.isfinite(float(value)) or not low <= float(value) <= high:
            raise ValueError()
        return float(value)
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"NOIRLab {key} needs verification.") from None


# Header keys kept with an observing setup and its AAVSO equipment.
KEYS = ("TELESCOP", "INSTRUME", "DTTELESC", "DTINSTRU", "DTCALDAT", "DTPROPID", "DETECTOR", "DATE-OBS", "EXPTIME",
        "OBJECT", "FILTER", "FILTERS", "FILTER1", "FILTER2", "FNAME1", "FNAME2", "FILTERID", "CCDSUM", "NAXIS1", "NAXIS2",
        "AIRMASS", "NLLAYOUT", "NLBAND", "NLROLE", "NLMD5", "SITELAT", "SITELONG", "SITEELEV")


def validate_header(header, role="science"):
    """Check a transcoded NOIRLab frame (the single-image header written by noirlab.transcode)."""
    profile = profile_for(header)
    if profile is None:
        raise ValueError("This NOIRLab camera is not verified yet.")
    layout = LAYOUTS.get(text(header.get("NLLAYOUT")))
    if (layout is None or layout["profile"] != profile["id"]
            or (header.get("NAXIS1"), header.get("NAXIS2")) != (layout["shape"][1], layout["shape"][0])
            or text(header.get("CCDSUM")) != layout["ccdsum"]):
        raise ValueError(GEOMETRY_ERROR)
    if role not in {"science", "bias", "dark", "flat"} or text(header.get("NLROLE")) != role:
        raise ValueError("This NOIRLab frame has a different calibration role.")
    exposure = number(header, "EXPTIME", 0, 10000)
    if (role == "bias") != (exposure == 0):
        raise ValueError("NOIRLab EXPTIME needs verification.")
    if role in {"science", "flat"}:
        code = band(header, role)
        if code is None or text(header.get("NLBAND")) != code or text(header.get("FILTER")) != BANDS[code]:
            raise ValueError(FILTER_ERROR)
    site = SITES[profile["site"]]
    for key, expected in (("SITELAT", site["latitude"]), ("SITELONG", site["longitude"]), ("SITEELEV", site["elevation"])):
        if abs(number(header, key, -1e4, 1e4) - expected) > .001:
            raise ValueError("Use the verified NOIRLab observing site.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?", text(header.get("DATE-OBS"))):
        raise ValueError("NOIRLab DATE-OBS needs verification.")
    return profile, layout


def is_noirlab(header):
    """A frame written by the NOIRLab importer (one assembled image of a reviewed camera)."""
    return profile_for(header) is not None and text(header.get("NLLAYOUT")) in LAYOUTS


def site(header):
    """The verified observing site of a NOIRLab frame, or None."""
    profile = profile_for(header)
    return dict(SITES[profile["site"]]) if profile else None


def filter_profile(header):
    """EXOTIC's standard passband for a verified NOIRLab filter, or None."""
    if not is_noirlab(header):
        return None
    role = text(header.get("NLROLE")) or "science"
    code = band(header, "flat" if role == "flat" else "science")
    if code is None or text(header.get("NLBAND")) != code or text(header.get("FILTER")) != BANDS[code]:
        return None
    label = filter_label(header)
    return {"name": BANDS[code], "bounds_nm": list(BOUNDS[code]), "source": BOUNDS_SOURCE,
            "basis": f"EXOTIC's standard FWHM for the AAVSO {code} band; the archive records the filter as {label}",
            "aliases": [BANDS[code], code], "archive_filter": label, "aavso_code": code}


def validate_selection(header, selection):
    """Observation settings must keep the frame's binning, passband and site."""
    _, layout = validate_header(header, text(header.get("NLROLE")) or "science")
    profile = filter_profile(header)
    if selection.pixel_binning != layout["ccdsum"].replace(" ", "x"):
        raise ValueError("Use the original NOIRLab pixel binning.")
    actual = (selection.filter_min_nm, selection.filter_max_nm)
    if (profile is None or selection.filter_name != profile["name"]
            or any(a is None or abs(a - b) > .001 for a, b in zip(actual, profile["bounds_nm"]))):
        raise ValueError("Use the verified NOIRLab filter and wavelength bounds.")
    place = site(header)
    for value, expected in ((selection.latitude, place["latitude"]), (selection.longitude, place["longitude"]),
                            (selection.elevation, place["elevation"])):
        if value is None or not math.isfinite(value) or abs(value - expected) > .001:
            raise ValueError("Use the verified NOIRLab observing site.")


def metadata(header):
    if not is_noirlab(header):
        return {}
    return {"instrument": "noirlab", "noirlab": {key: header[key] for key in KEYS if key in header}}


def acknowledgement():
    return ACKNOWLEDGEMENT


def equipment_from_metadata(setup):
    header = dict(setup.get("noirlab", {}))
    profile, _ = validate_header(header, "science")
    place = SITES[profile["site"]]
    for key, expected in (("latitude", place["latitude"]), ("longitude", place["longitude"]), ("elevation", place["elevation"])):
        if abs(number(setup, key, -500, 10000) - expected) > .001:
            raise ValueError("Use the verified NOIRLab observing site.")
    code = header["NLBAND"]
    # One record per telescope and passband: nothing here depends on binning, proposal or night.
    name = f"{profile['telescope']} {profile['camera']} {BANDS[code]}"
    focal = round(206.264806247 * profile["pixel_um"] / profile["pixel_scale"])
    gain, noise = profile.get("gain"), profile.get("read_noise")
    width, height = profile["detector"]
    return {"instrument": "noirlab", "site_name": place["name"], "equipment_name": name,
            "latitude": str(setup["latitude"]), "longitude": str(setup["longitude"]), "altitude": str(setup["elevation"]),
            "telescope": profile["telescope"], "aperture": str(profile["aperture"]), "focal_length": str(focal),
            "camera": profile["camera_model"], "gain": "" if gain is None else f"{gain:g}",
            "readout_noise": "" if noise is None else f"{noise:g}", "dark_current": "", "linearity": "",
            "width": str(width), "height": str(height), "pixel_width": f"{profile['pixel_um']:g}",
            "pixel_height": f"{profile['pixel_um']:g}", "filters": BANDS[code], "source": profile["source"],
            "program": "Public NOIRLab Astro Data Archive raw frames; calibrated with the night's archive bias and flat frames",
            "extra_comments": f"{name}; {profile['pixel_um']:g} micron unbinned pixels; focal length from the documented "
                              f"{profile['pixel_scale']:g} arcsec/pixel; passband {BANDS[code]} ({code}); "
                              f"overscan removed, amplifiers assembled without resampling. {profile['source']}"}
