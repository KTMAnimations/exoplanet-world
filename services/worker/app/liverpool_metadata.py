"""Reviewed Liverpool configurations; unknown hardware/passbands fail closed.

IO:O transmission measurements and hardware history:
https://telescope.livjm.ac.uk/TelInst/Inst/IOO/
Site: https://telescope.livjm.ac.uk/TelInst/Spec/
RISE history: https://telescope.livjm.ac.uk/TelInst/Inst/RISE/
"""
import math

SOURCE = "https://telescope.livjm.ac.uk/TelInst/Inst/IOO/"
SITE_SOURCE = "https://telescope.livjm.ac.uk/TelInst/Spec/"
# FWHM crossings, linearly interpolated from the observatory's measured filter
# transmission, in nm. These are explicit EXOTIC custom bounds, never aliases
# to generic Sloan/Johnson bands. SDSS-Z is open-ended in the published curve;
# it requires a detector response before an upper bound can be defined.
FILTERS = {
    "SDSS-U": (313.795, 381.876, "bf766fa4cff9a1ba7e73847923f965e4b598ca726b132d33c3ee13aa44dd51a5"),
    "SDSS-G": (402.818, 552.669, "efaba5109fadf9c4d87d9cdeeb5d4edcf9f096140af53704661abd6f64717c75"),
    "SDSS-R": (552.946, 682.800, "e7a08e7f07a4279be5b96c27f5aba7444899aff4942547648ce894cb28d1af51"),
    "SDSS-I": (695.694, 834.847, "bc8a58ef080a94c77c71a29694fcc6aa57577107431562c26bb7bb2b116697a9"),
    "BESSELL-B": (385.170, 480.406, "42ee23ac7bc8895cd6d10d2f7e956bec948d05d3b863e233e51b3bdd0bc3bb7a"),
    "BESSELL-V": (490.498, 577.064, "5a9c84ab8759f72878b0fe084d0ae5a7db1b48817581b9a117da02a94eee6749"),
}
KEYS = ("ORIGIN", "TELESCOP", "INSTRUME", "DETECTOR", "DATE-OBS", "EXPTIME", "REQEXP", "NTPERROR",
        "FILTER1", "FILTER2", "FILTER3", "CCDXBIN", "CCDYBIN", "NAXIS1", "NAXIS2", "PIXSCALE",
        "GAIN", "READNOIS", "PROPID", "GROUPID", "OBSID", "RUNNUM", "EXPTOTAL", "EXPID", "L1DATE",
        "L1STATZE", "L1STATFL", "L1STATTR", "L1STATDA", "L1STATFR", "L1ZERO", "L1FLAT", "L1DARK")


def is_liverpool(header):
    return str(header.get("TELESCOP", "")).strip().lower() == "liverpool telescope" and str(header.get("ORIGIN", "")).strip() == "Liverpool JMU"


def listing_filter_error(camera, band, night):
    if camera == "RISE":
        return "RISE filter history needs verification before import."
    bands = [x.strip().upper() for x in band.split(",") if x.strip().upper() != "CLEAR"]
    if camera != "IO:O" or night < "2012-07-01" or len(bands) != 1 or bands[0] not in FILTERS:
        return "This Liverpool filter configuration is not verified yet."
    return None


def filter_profile(header):
    if not is_liverpool(header) or str(header.get("INSTRUME", "")).strip().upper() != "IO:O":
        return None
    band = str(header.get("FILTER1", "")).strip().upper()
    if (band not in FILTERS or str(header.get("DATE-OBS", "")) < "2012-07-01"
            or any(str(header.get(k, "")).strip().lower() != "clear" for k in ("FILTER2", "FILTER3"))):
        return None
    lower, upper, checksum = FILTERS[band]
    filename = band if band.startswith("SDSS") else band.replace("BESSELL", "Bessell")
    return {"name": "Liverpool IO:O " + filename, "bounds_nm": [lower, upper],
            "source": SOURCE + "IOO_" + filename + ".txt", "sha256": checksum,
            "basis": "FWHM of Liverpool's measured filter transmission"}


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
    if "CCD231" not in str(header.get("DETECTOR", "")).upper().replace(" ", ""):
        raise ValueError("This Liverpool detector is not verified yet.")
    if any(header.get(k) != 1 for k in ("L1STATZE", "L1STATTR", "L1STATFL")) or not all(header.get(k) for k in ("L1ZERO", "L1FLAT", "L1DATE")):
        raise ValueError("Liverpool bias, trim or flat calibration is incomplete.")
    bx, by = (number(header, k, 1, 2) for k in ("CCDXBIN", "CCDYBIN"))
    if bx != by or bx not in {1, 2} or header.get("NAXIS1") != 4096 // bx or header.get("NAXIS2") != 4112 // by:
        raise ValueError("This Liverpool image geometry is not verified yet.")
    scale = number(header, "PIXSCALE", .01, 5)
    if not .95 <= scale / (.15 * bx) <= 1.05:
        raise ValueError("Liverpool pixel scale disagrees with its detector.")
    exposure = number(header, "EXPTIME", .001, 10000)
    # The iris shutter was replaced in March 2022. Keep the transition month
    # conservative until the exact commissioning boundary is validated.
    if str(header["DATE-OBS"]) < "2022-04-01" and exposure < 20:
        raise ValueError("Short IO:O exposures need shutter correction review.")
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
    band, bx = str(header["FILTER1"]).strip(), int(header["CCDXBIN"])
    name = f"Liverpool IO:O {band} {bx}x{bx}"
    return {"instrument": "liverpool", "site_name": "Liverpool Telescope (ORM)", "equipment_name": name,
            "latitude": str(setup["latitude"]), "longitude": str(setup["longitude"]), "altitude": str(setup["elevation"]),
            "telescope": "Liverpool Telescope", "aperture": "2000",
            "focal_length": str(round(206.264806247 * 15 * bx / float(header["PIXSCALE"]))),
            "camera": "IO:O e2v CCD 231-84", "gain": str(header["GAIN"]), "readout_noise": str(header["READNOIS"]),
            "dark_current": "", "linearity": "", "width": "4096", "height": "4112",
            "pixel_width": "15", "pixel_height": "15", "filters": band, "source": SOURCE,
            "program": "Public Liverpool Telescope archival data; pipeline calibration preserved",
            "extra_comments": f"{name}; 15 micron pixels; focal length from FITS PIXSCALE; gain/read noise from original FITS. {SOURCE}"}
