"""Reviewed Liverpool configurations; unknown hardware/passbands fail closed.

IO:O transmission measurements and hardware history:
https://telescope.livjm.ac.uk/TelInst/Inst/IOO/
Site: https://telescope.livjm.ac.uk/TelInst/Spec/
RISE history: https://telescope.livjm.ac.uk/TelInst/Inst/RISE/
"""
import math

SOURCE = "https://telescope.livjm.ac.uk/TelInst/Inst/IOO/"
SITE_SOURCE = "https://telescope.livjm.ac.uk/TelInst/Spec/"
RISE_SOURCE = "https://telescope.livjm.ac.uk/TelInst/Inst/RISE/"
RISE_DESIGN = "https://arxiv.org/abs/0809.3351"
RISE_FILTER_SOURCE = "https://www.schott.com/en-se/products/optical-filter-glass/-/media/project/onex/products/o/optical-filter-glass/downloads/schott-datasheet-collection-filter-en_112019.pdf"
# Original RISE: Steele et al. (2008), 3 mm OG515 + 2 mm KG5. Product of
# SCHOTT's reference-thickness tables (pp. 84/136), then linear FWHM crossings.
# This is NOT the current observatory KG3 curve (515.158–700.690 nm with CCD QE).
# The archived 10 nm samples and independent calculation are retained in tests.
RISE_KG5_BOUNDS = (514.979, 691.048)
# Post-2020 fixed V+R response supplied by the observatory, including CCD QE.
# The archive still calls this og515+kg5: the exact 720 x 5 s sequence in
# Panizo-Espinar et al. (2024), Table 1 epoch 1, has that FITS label while
# section 2.1 identifies OG515 + KG3. Resolve by instrument era, not glass name.
RISE_VR_SOURCE = RISE_SOURCE + "rise_vr_ccd_combined.txt"
RISE_VR_PUBLICATION = "https://doi.org/10.1051/0004-6361/202347955"
RISE_VR_BOUNDS = (515.158, 700.690)
RISE_VR_SHA256 = "20fbc540265e3fbd618a4604e9f6e55cde57855d460aa0d072eeb21cbb32446c"
RISE_VR_START = "2020-01-14"  # Exclude the 13 January filter-change day.
# FWHM crossings, linearly interpolated from the observatory's measured filter
# transmission, in nm. These are explicit EXOTIC custom bounds, never aliases
# to generic Sloan/Johnson bands. For long-pass SDSS-Z, multiply the measured
# filter, CCD QE and cryostat window from LT Technical Note 1's data table.
# Its detector defines the red cutoff; preserve the other six existing bands.
IOO_RESPONSE_SOURCE = "https://doi.org/10.6084/m9.figshare.4659466.v1"
FILTERS = {
    "SDSS-U": (313.795, 381.876, "bf766fa4cff9a1ba7e73847923f965e4b598ca726b132d33c3ee13aa44dd51a5"),
    "SDSS-G": (402.818, 552.669, "efaba5109fadf9c4d87d9cdeeb5d4edcf9f096140af53704661abd6f64717c75"),
    "SDSS-R": (552.946, 682.800, "e7a08e7f07a4279be5b96c27f5aba7444899aff4942547648ce894cb28d1af51"),
    "SDSS-I": (695.694, 834.847, "bc8a58ef080a94c77c71a29694fcc6aa57577107431562c26bb7bb2b116697a9"),
    "SDSS-Z": (834.707, 938.448, "763ad5968373ad767ee1368cbd1db7ff529aef48023fad9df31bcdfd17f07f10"),
    "BESSELL-B": (385.170, 480.406, "42ee23ac7bc8895cd6d10d2f7e956bec948d05d3b863e233e51b3bdd0bc3bb7a"),
    "BESSELL-V": (490.498, 577.064, "5a9c84ab8759f72878b0fe084d0ae5a7db1b48817581b9a117da02a94eee6749"),
}
KEYS = ("ORIGIN", "TELESCOP", "INSTRUME", "DETECTOR", "DATE-OBS", "EXPTIME", "REQEXP", "NTPERROR",
        "FILTER1", "FILTER2", "FILTER3", "CCDXBIN", "CCDYBIN", "NAXIS1", "NAXIS2", "PIXSCALE",
        "GAIN", "READNOIS", "PROPID", "GROUPID", "OBSID", "RUNNUM", "EXPTOTAL", "EXPID", "L1DATE",
        "L1STATZE", "L1STATFL", "L1STATTR", "L1STATDA", "L1STATDM", "L1DARKSC", "L1STATFR", "L1ZERO", "L1FLAT", "L1DARK")


def rise_filter_error(band, night):
    if "2017-07-26" <= night < RISE_VR_START:
        return "RISE IR720 (I+Z) needs a measured response curve."
    if night >= RISE_VR_START:
        if band.strip().lower() in {"og515+kg5", "og515+kg3"}:
            return None
        return "This RISE filter configuration is not verified yet."
    if not "2008-03-01" <= night < "2017-07-26" or band.strip().lower() != "og515+kg5":
        return "This RISE filter and date do not match the verified configuration."
    return None


def is_liverpool(header):
    return str(header.get("TELESCOP", "")).strip().lower() == "liverpool telescope" and str(header.get("ORIGIN", "")).strip() == "Liverpool JMU"


def is_rise(header):
    return is_liverpool(header) and str(header.get("INSTRUME", "")).strip().upper() == "RISE"


def nominal_liverpool_wcs(header):
    # LT retains telescope pointing cards when fitting the field stars failed.
    return (str(header.get("TELESCOP", "")).strip().lower() == "liverpool telescope"
            and str(header.get("WCS_ERR", 0)).strip() != "0")


def exposure_error(camera, utc_date, seconds):
    if camera == "RISE" and seconds < .6:
        return "This RISE exposure is below the verified timing range."
    # The IO:O iris shutter changed in March 2022. Match FITS validation.
    if camera == "IO:O" and utc_date < "2022-04-01" and seconds < 20:
        return "Short IO:O exposures need shutter correction review."
    return None


def listing_filter_error(camera, band, night):
    if camera == "RISE":
        return rise_filter_error(band, night)
    bands = [x.strip().upper() for x in band.split(",") if x.strip().upper() != "CLEAR"]
    if camera != "IO:O" or night < "2012-07-01" or len(bands) != 1 or bands[0] not in FILTERS:
        return "This Liverpool filter configuration is not verified yet."
    return None


def filter_profile(header):
    if not is_liverpool(header):
        return None
    if str(header.get("INSTRUME", "")).strip().upper() == "RISE":
        if (rise_filter_error(str(header.get("FILTER1", "")), str(header.get("DATE-OBS", ""))[:10])
                or str(header.get("FILTER2", "")).lower() != "dummy" or header.get("FILTER3") not in (None, "", "Dummy")):
            return None
        if str(header["DATE-OBS"])[:10] >= RISE_VR_START:
            return {"name": "Liverpool RISE V+R", "bounds_nm": list(RISE_VR_BOUNDS),
                    "source": RISE_VR_SOURCE, "sha256": RISE_VR_SHA256,
                    "instrument_source": RISE_SOURCE, "publication": RISE_VR_PUBLICATION,
                    "equipment_filter": "V+R",
                    "basis": "FWHM of Liverpool's post-2020 RISE V+R filter and CCD response; og515+kg5 is the archive label"}
        return {"name": "Liverpool RISE OG515+KG5", "bounds_nm": list(RISE_KG5_BOUNDS),
                "source": RISE_FILTER_SOURCE, "instrument_source": RISE_DESIGN,
                "basis": "FWHM of SCHOTT OG515 (3 mm) × KG5 (2 mm), the original RISE filter"}
    if str(header.get("INSTRUME", "")).strip().upper() != "IO:O":
        return None
    band = str(header.get("FILTER1", "")).strip().upper()
    if (band not in FILTERS or str(header.get("DATE-OBS", "")) < "2012-07-01"
            or any(str(header.get(k, "")).strip().lower() != "clear" for k in ("FILTER2", "FILTER3"))):
        return None
    lower, upper, checksum = FILTERS[band]
    filename = band if band.startswith("SDSS") else band.replace("BESSELL", "Bessell")
    return {"name": "Liverpool IO:O " + filename, "bounds_nm": [lower, upper],
            "source": IOO_RESPONSE_SOURCE if band == "SDSS-Z" else SOURCE + "IOO_" + filename + ".txt", "sha256": checksum,
            "basis": "FWHM of Liverpool's SDSS-Z transmission × CCD QE × cryostat window" if band == "SDSS-Z"
            else "FWHM of Liverpool's measured filter transmission"}


def number(header, key, low, high):
    try:
        value = float(header[key])
        if isinstance(header[key], bool) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError()
        return value
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"Liverpool {key} needs verification.") from None


def validate_header(header):
    if not filter_profile(header):
        raise ValueError("This Liverpool filter configuration is not verified yet.")
    rise = str(header.get("INSTRUME", "")).upper() == "RISE"
    detector = str(header.get("DETECTOR", "")).upper().replace(" ", "")
    if (rise and detector != "EEV1024X1024ANDOR") or (not rise and "CCD231" not in detector):
        raise ValueError("This Liverpool detector is not verified yet.")
    if any(header.get(k) != 1 for k in ("L1STATZE", "L1STATTR", "L1STATFL")) or not all(header.get(k) for k in ("L1ZERO", "L1FLAT", "L1DATE")):
        raise ValueError("Liverpool bias, trim or flat calibration is incomplete.")
    bx, by = (number(header, k, 1, 2) for k in ("CCDXBIN", "CCDYBIN"))
    geometry = ((header.get("NAXIS1"), header.get("NAXIS2")) == (513, 513) and bx == by == 2) if rise else (
        bx == by and bx in {1, 2} and header.get("NAXIS1") == 4096 // bx and header.get("NAXIS2") == 4112 // by)
    if not geometry:
        raise ValueError("This Liverpool image geometry is not verified yet.")
    scale = number(header, "PIXSCALE", .01, 5)
    if not .95 <= scale / ((.54 if rise else .15) * bx) <= 1.05:
        raise ValueError("Liverpool pixel scale disagrees with its detector.")
    exposure = number(header, "EXPTIME", .001, 10000)
    error = exposure_error("RISE" if rise else "IO:O", str(header["DATE-OBS"])[:10], exposure)
    if error:
        raise ValueError(error)
    if rise:
        if header.get("L1STATDA") != 1 or not (header.get("L1DARK") or header.get("L1STATDM") == 1 and number(header, "L1DARKSC", 0, 1000) > 0):
            raise ValueError("RISE dark calibration is incomplete.")
        number(header, "NTPERROR", 0, 1000)
    number(header, "GAIN", .001, 1000)
    number(header, "READNOIS", 0, 1000)


def metadata(header):
    if not is_liverpool(header):
        return {}
    return {"instrument": "liverpool", "liverpool": {k: header[k] for k in KEYS if k in header}}


def validate_selection(header, selection):
    validate_header(header)
    profile = filter_profile(header)
    if selection.pixel_binning != f"{int(header['CCDXBIN'])}x{int(header['CCDYBIN'])}":
        raise ValueError("Use the original Liverpool pixel binning.")
    actual = (selection.filter_min_nm, selection.filter_max_nm)
    if selection.filter_name != profile["name"] or any(a is None or abs(a - b) > .001 for a, b in zip(actual, profile["bounds_nm"])):
        raise ValueError("Use the verified Liverpool filter and wavelength bounds.")
    for value, expected in ((selection.latitude, 28.7624), (selection.longitude, -17.8792), (selection.elevation, 2363)):
        if value is None or not math.isfinite(value) or abs(value - expected) > .001:
            raise ValueError("Use the verified Liverpool observing site.")


def equipment_from_metadata(setup):
    header = {**setup.get("liverpool", {}), "TELESCOP": "Liverpool Telescope"}
    validate_header(header)
    for key, expected in (("latitude", 28.7624), ("longitude", -17.8792), ("elevation", 2363)):
        if abs(number(setup, key, -500, 10000) - expected) > .001:
            raise ValueError("Use the verified Liverpool observing site.")
    raw_band, bx = str(header["FILTER1"]).strip(), int(header["CCDXBIN"])
    profile = filter_profile(header)
    band = profile.get("equipment_filter", raw_band)
    rise = str(header["INSTRUME"]).upper() == "RISE"
    instrument, pitch, width, height = ("RISE", 13, "1024", "1024") if rise else ("IO:O", 15, "4096", "4112")
    name = f"Liverpool {instrument} {band} {bx}x{bx}"
    source = profile.get("instrument_source", RISE_DESIGN if rise else SOURCE)
    filter_note = f" Archive filter: {raw_band}; response: {profile['source']}." if band != raw_band else ""
    return {"instrument": "liverpool", "site_name": "Liverpool Telescope (ORM)", "equipment_name": name,
            "latitude": str(setup["latitude"]), "longitude": str(setup["longitude"]), "altitude": str(setup["elevation"]),
            "telescope": "Liverpool Telescope", "aperture": "2000",
            "focal_length": str(round(206.264806247 * pitch * bx / float(header["PIXSCALE"]))),
            "camera": "RISE Andor / e2v CCD47-20" if rise else "IO:O e2v CCD 231-84", "gain": str(header["GAIN"]), "readout_noise": str(header["READNOIS"]),
            "dark_current": "", "linearity": "", "width": width, "height": height,
            "pixel_width": str(pitch), "pixel_height": str(pitch), "filters": band, "source": source,
            "program": "Public Liverpool Telescope archival data; pipeline calibration preserved",
            "extra_comments": f"{name}; {pitch} micron pixels; focal length from FITS PIXSCALE; gain/read noise from original FITS. {source}{filter_note}"}
