"""reviewed noirlab cameras fail closed on unknown"""
import math
import re

ARCHIVE = "https://astroarchive.noirlab.edu/"
ACKNOWLEDGEMENT_SOURCE = "https://astroarchive.noirlab.edu/about/"
#quoted from noirlab acknowledgment section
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

#reviewed profile per archive camera
PROFILES = {
    ("ct09m", "ccd_imager"): {
        "id": "ct09m", "telescope": "CTIO 0.9 m", "site": "CTIO", "aperture": 900, "camera": "Tek2K",
        "camera_model": "CFCCD Tek2K", "TELESCOP": ("CTIO 0.9 meter telescope",), "INSTRUME": "cfccd",
        "pixel_um": 24, "pixel_scale": .401, "detector": (2048, 2046), "source": TEK2K_SOURCE,
        #gain and read noise match archived frames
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

#aavso code to exotic filter name
BANDS = {"B": "Johnson B", "V": "Johnson V", "R": "Cousins R", "I": "Cousins I",
         "SG": "Sloan g", "SR": "Sloan r", "SI": "Sloan i", "SZ": "Sloan z"}
#exotic fwhm bounds for same names
BOUNDS = {"B": (391.6, 480.6), "V": (502.8, 586.8), "R": (561.7, 719.7), "I": (721.0, 875.0),
          "SG": (402.5, 551.5), "SR": (553.1, 693.1), "SI": (697.5, 827.5), "SZ": (841.2, 978.2)}
BOUNDS_SOURCE = "https://www.aavso.org/filters"
FILTER_ERROR = "This NOIRLab filter is not verified yet."
GEOMETRY_ERROR = "This NOIRLab image geometry is not verified yet."

#ctio 0.9 m filter wheel layout
CT09M_BANDS = {"b": ("B", "BTek2"), "nv": ("V", "VTek2"), "ov": ("V", "OldV"), "r": ("R", "RTek2"), "i": ("I", "I-KC31")}
#older wheels reused filter positions
CT09M_NAMES = {
    ("v", 'Vtek2 :5475/1000 3"x3"'): "V", ("v", 'Vtek2 :5475/1000 3"x3'): "V",
    ("v", 'Vtek3 : 5588/1127 3"x3"'): "V", ("v", "Vtek#1"): "V",
    ("i", 'I-KC#31:8075/1500 3"x3"'): "I", ("i", 'I-KC#31:8075/1500 3"x3'): "I",
    ("i", "I-KC#31 :8075/1500 3x3"): "I", ("i", "I-KC#31:8075/1500"): "I",
    ("r", "R tek #2 3x3"): "R", ("z", "SLOAN z 4x4"): "SZ",
}
CT09M_LEGACY_FILTERS = frozenset(name for _, name in CT09M_NAMES)
#y4kcam filterid labels are case sensitive
Y4KCAM_BANDS = {"B": "B", "V": "V", "R": "R", "I": "I", "I bessell Soar": "I",
                "g sloan": "SG", "sdss-g": "SG", "r sloan": "SR", "sdss-r": "SR",
                "i sloan": "SI", "sdss-i": "SI", "sloan z": "SZ", "sdss-z": "SZ"}
SOI_BANDS = {**{f"{b} Bessell": b for b in "BVRI"}, **{f"{b} SDSS": "S" + b.upper() for b in "griz"}}


def _tek_window(amp, ccdsec):
    trim, bias = "[31:1054,1:1024]", "[1065:1118,1:1024]"
    return {
        "profile": "ct09m", "ccdsum": "1 1", "shape": (1024, 1024), "hdus": 2,
        "headers": {1: {"NAXIS1": 1118, "NAXIS2": 1024, "CCDSUM": "1 1", "AMPLIST": amp,
                        "TRIMSEC": trim, "BIASSEC": bias}},
        "sections": {"DETECTOR": "Tek2K_3", "NAMPSYX": "1 1", "CCDSEC": ccdsec, "DATASEC": "[1:1054,1:1024]",
                     "TSEC" + amp: trim, "BSEC" + amp: bias},
        "pieces": [(1, (0, 1024, 30, 1054), (0, 0), (0, 1024, 1064, 1118))],
        "note": "single amplifier window trimmed to the recorded 1024 by 1024 region.",
    }


def _tek_split(width, height, binning, amps, columns, rows, note, *, roi=None, edge=0):
    """verify amplifier sections before trimming pixels"""
    sections = {"DETECTOR": "Tek2K_3", "NAMPSYX": f"{len(rows)} 2"}
    if roi:
        sections["ROISEC00"] = roi
    pieces = []
    dy = 0
    for number, y0, y1, start, stop in rows:
        dx = 0
        for side, (x0, x1, b0, b1) in enumerate(columns, 1):
            amp = f"{number}{side}"
            sections["TSEC" + amp] = f"[{x0 + 1}:{x1},{y0 + 1}:{y1}]"
            sections["BSEC" + amp] = f"[{b0 + 1}:{b1},{y0 + 1}:{y1}]"
            left, right = (x0 + edge, x1) if side == 1 else (x0, x1 - edge)
            pieces.append((1, (start, stop, left, right), (dy, dx), (start, stop, b0, b1)))
            dx += right - left
        dy += stop - start
    return {
        "profile": "ct09m", "ccdsum": binning, "shape": (dy, dx), "hdus": 2,
        "headers": {1: {"NAXIS1": width, "NAXIS2": height, "CCDSUM": binning, "AMPLIST": amps,
                        "TRIMSEC": None, "BIASSEC": None}},
        "sections": sections, "pieces": pieces, "note": note,
    }


#verified readout layouts per amplifier piece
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
    "ct09m-window11": _tek_window("11", "[502:1555,512:1535]"),
    "ct09m-window21": _tek_window("21", "[503:1556,513:1536]"),
    "ct09m-dual": _tek_split(
        1124, 1024, "1 1", "21 22", ((0, 512, 522, 562), (612, 1124, 562, 602)), ((2, 0, 1024, 0, 1023),),
        "two amplifiers with central overscan and the charge accumulation in row 1024 removed.",
        roi="[383:1536,513:1536]"),
    "ct09m-quad-2x2": _tek_split(
        1172, 1022, "2 2", "11 21 12 22", ((10, 522, 532, 586), (650, 1162, 586, 640)),
        ((1, 0, 511, 0, 511), (2, 511, 1022, 511, 1022)),
        "four binned amplifiers trimmed to TSEC, excluding the partial columns at the central overscan."),
    "ct09m-quad-1x1": _tek_split(
        2168, 2048, "1 1", "11 12 21 22", ((10, 1034, 1044, 1084), (1134, 2158, 1084, 1124)),
        ((1, 0, 1024, 0, 1023), (2, 1024, 2048, 1025, 2048)),
        "four amplifiers with central overscan, half-response rows 1024 and 1025 and high-response outer columns removed.",
        roi="[1:2048,1:2048]", edge=1),
    "ct09m-upper": {
        #verified target coverage for this sequence only
        "verified_sequence": "25b0eb6e91ad2a6b4317327845e9378183d6162e2beb61dccc03b9d32af1b1bb",
        "profile": "ct09m", "ccdsum": "1 1", "shape": (1023, 2046), "hdus": 2, "used_amps": "21 22",
        "headers": {1: {"NAXIS1": 2196, "NAXIS2": 2046, "CCDSUM": "1 1", "AMPLIST": "11 21 12 22",
                        "TRIMSEC": None, "BIASSEC": None}},
        "sections": {"DETECTOR": "Tek2K_3", "NAMPSYX": "2 2", "DTCALDAT": "2014-02-12",
                     "TSEC21": "[11:1034,1024:2046]", "BSEC21": "[1045:1098,1024:2046]",
                     "TSEC22": "[1163:2186,1024:2046]", "BSEC22": "[1099:1152,1024:2046]"},
        "pieces": [(1, (1023, 2046, 11, 1034), (0, 0), (1023, 2046, 1044, 1098)),
                   (1, (1023, 2046, 1162, 2185), (0, 1023), (1023, 2046, 1098, 1152))],
        "note": "upper amplifiers 21 and 22 only. Lower amplifiers failed flat checks. Overscan and outer columns removed.",
    },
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
    "soi-567": {
        "profile": "soar", "ccdsum": "2 2", "shape": (2028, 2048), "hdus": 5,
        "headers": {index: {"EXTNAME": f"im{index}", "NAXIS1": 567, "NAXIS2": 2048, "CCDSUM": "2 2",
                            "DETSEC": f"[{1024 * (index - 1) + 1}:{1024 * index},1:4096]",
                            "CCDSEC": "[1:1024,1:4096]" if index % 2 else "[1025:2048,1:4096]",
                            "DATASEC": "[29:540,1:2048]" if index % 2 else "[28:539,1:2048]",
                            "TRIMSEC": "[29:540,1:2048]" if index % 2 else "[28:539,1:2048]",
                            "BIASSEC": "[541:567,1:2048]" if index % 2 else "[1:27,1:2048]"}
                    for index in (1, 2, 3, 4)},
        "pieces": [(index, (20, 2048, 28, 540) if index % 2 else (20, 2048, 27, 539),
                    (0, 512 * (index - 1)), (20, 2048, 546, 567) if index % 2 else (20, 2048, 0, 21))
                   for index in (1, 2, 3, 4)],
        "note": "four amplifiers trimmed to DATASEC from row 21 and placed by DETSEC. The two CCDs abut without the sky gap.",
    },
    "soi-568": {
        "profile": "soar", "ccdsum": "2 2", "shape": (2028, 2048), "hdus": 5,
        "headers": {index: {"EXTNAME": name, "NAXIS1": 568, "NAXIS2": 2048, "CCDSUM": "2 2", "DATASEC": data,
                            "BIASSEC": bias, "DETSEC": detector} for index, (name, data, bias, detector) in _SOI_568.items()},
        "pieces": [(index, (20, 2048, 28, 540), (0, 512 * (index - 1)), (20, 2048, 546, 568) if index % 2 else (20, 2048, 0, 20))
                   for index in (1, 2, 3, 4)],
        "note": SOI_NOTE},
}
SOI_LAYOUTS = frozenset(key for key, layout in LAYOUTS.items() if layout["profile"] == "soar")
TEK_LAYOUTS = frozenset(key for key, layout in LAYOUTS.items() if layout["profile"] == "ct09m")


def text(value):
    return re.sub(r"\s+", " ", str(value)).strip() if value is not None else ""


def layout_for(headers):
    """verified layout id for original headers"""
    profile = profile_for({**headers[0], **(headers[1] if len(headers) > 1 else {})})
    for key, layout in LAYOUTS.items():
        if (profile is not None and layout["profile"] == profile["id"] and len(headers) == layout["hdus"]
                and all(text(headers[1].get(k)) == text(v) for k, v in layout.get("sections", {}).items())
                and all(text(headers[index].get(name)) == text(value)
                        for index, expected in layout["headers"].items() for name, value in expected.items())):
            if layout["profile"] == "ct1m" and not text(headers[1].get("CLIENTRC", "osu4k_4amp.icf")).endswith("osu4k_4amp.icf"):
                continue
            return key
    return None


def row_layout(row):
    """layout a search row identifies alone"""
    profile = profile_for(row)
    if profile is None:
        return None
    if profile["id"] == "soar":
        return ""  #soi geometry is not archive indexed
    candidates = [key for key, layout in LAYOUTS.items() if layout["profile"] == profile["id"]
                  and all(text(row.get(k)) == text(v) for k, v in layout["headers"][1].items())
                  and all(text(row[k]) == text(v) for k, v in layout.get("sections", {}).items() if k in row)]
    return candidates[0] if len(candidates) == 1 else None


def profile_for(header):
    """reviewed profile for row or header"""
    archive = (text(header.get("DTTELESC") or header.get("telescope")).lower(),
               text(header.get("DTINSTRU") or header.get("instrument")).lower())
    profile = PROFILES.get(archive)
    if (profile and text(header.get("TELESCOP")) in ("", *profile["TELESCOP"])
            and text(header.get("INSTRUME")).lower() in ("", profile["INSTRUME"].lower())):
        return profile
    return None


def band(header, role="science"):
    """aavso filter code for reviewed passband"""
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
        return code if code and recorded in ("", name) else CT09M_NAMES.get((second.lower(), recorded))
    if profile["id"] == "ct1m":
        return Y4KCAM_BANDS.get(text(header.get("FILTERID")))
    wheels = [text(header.get(key)) for key in ("FILTER1", "FILTER2")]
    used = [re.sub(r"^s\d{4} ", "", wheel) for wheel in wheels if wheel and not re.fullmatch(r"s\d{4} Open", wheel)]
    if len(used) != 1 or not all(re.fullmatch(r"s\d{4} .+", wheel) for wheel in wheels):
        return None
    return SOI_BANDS.get(used[0])


def filter_label(header):
    """archive filter wording for display"""
    wheels = [text(header.get(key)) for key in ("FILTER1", "FILTER2")]
    recorded = text(header.get("FNAME2"))
    if (wheels[1].lower(), recorded) in CT09M_NAMES:
        return recorded
    if all(re.fullmatch(r"s\d{4} .+", wheel) for wheel in wheels):  #soi names the wheel in use
        return " + ".join(wheel for wheel in wheels if not re.fullmatch(r"s\d{4} Open", wheel)) or "Open"
    for key in ("FILTERID", "FILTERS", "FILTER2", "FILTER1", "ifilter"):
        if text(header.get(key)):
            return text(header[key])
    return ""


def airmass(header):
    """airmass or secz unless impossible"""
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


#header keys kept with observing setup
KEYS = ("TELESCOP", "INSTRUME", "DTTELESC", "DTINSTRU", "DTCALDAT", "DTPROPID", "DETECTOR", "DATE-OBS", "EXPTIME",
        "OBJECT", "FILTER", "FILTERS", "FILTER1", "FILTER2", "FNAME1", "FNAME2", "FILTERID", "CCDSUM", "NAXIS1", "NAXIS2",
        "AIRMASS", "NLLAYOUT", "NLBAND", "NLROLE", "NLMD5", "SITELAT", "SITELONG", "SITEELEV",
        "GTGAIN11", "GTGAIN12", "GTGAIN21", "GTGAIN22", "GTRON11", "GTRON12", "GTRON21", "GTRON22")


def validate_header(header, role="science"):
    """validate transcoded noirlab frame"""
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
    """frame written by noirlab importer"""
    return profile_for(header) is not None and text(header.get("NLLAYOUT")) in LAYOUTS


def site(header):
    """verified observing site of frame"""
    profile = profile_for(header)
    return dict(SITES[profile["site"]]) if profile else None


def filter_profile(header):
    """exotic passband for verified noirlab filter"""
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
    """settings must keep binning passband and site"""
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


def _common_setting(header, amps, prefix):
    #omit varying or missing amplifier values
    try:
        values = {number(header, prefix + amp, .01, 100) for amp in amps}
    except ValueError:
        return None
    return values.pop() if len(values) == 1 else None


def equipment_from_metadata(setup):
    header = dict(setup.get("noirlab", {}))
    profile, layout = validate_header(header, "science")
    place = SITES[profile["site"]]
    for key, expected in (("latitude", place["latitude"]), ("longitude", place["longitude"]), ("elevation", place["elevation"])):
        if abs(number(setup, key, -500, 10000) - expected) > .001:
            raise ValueError("Use the verified NOIRLab observing site.")
    code = header["NLBAND"]
    #one record per telescope and passband
    name = f"{profile['telescope']} {profile['camera']} {BANDS[code]}"
    focal = round(206.264806247 * profile["pixel_um"] / profile["pixel_scale"])
    gain, noise = profile.get("gain"), profile.get("read_noise")
    if "sections" in layout:
        amps = layout.get("used_amps", layout["headers"][1]["AMPLIST"]).split()
        gain = _common_setting(header, amps, "GTGAIN")
        noise = _common_setting(header, amps, "GTRON")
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
