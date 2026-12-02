"""EXOTIC report import/refit adapted from TransitLab's MIT report importer.

Use the report's orbital priors and measured light curve. Stellar parameters
are explicitly reviewed; EXOTIC 4.3.1 recomputes limb darkening, so this is a
new fit and cannot promise bit-for-bit reproduction of the original result.
"""
import hashlib
import json
import math
import re
from pathlib import Path

import numpy as np
import requests
from astropy.io import fits
from astropy.time import Time

from .models import ObservationMetadata, RefitSettings
from .observation_settings import settings_from_header
from .catalog_targets import planet_host, resolve_planet_coordinates

STELLAR_KEYS = ("ra", "dec", "st_teff", "st_tefferr1", "st_tefferr2", "st_met", "st_meterr1", "st_meterr2", "st_logg", "st_loggerr1", "st_loggerr2")


def number(value, label):
    try:
        result = float(value)
        if not math.isfinite(result):
            raise ValueError()
        return result
    except (ValueError, TypeError):
        raise ValueError(f"The report needs a finite {label}") from None


def parse_report(path: Path) -> dict:
    if path.stat().st_size > 5_000_000:
        raise ValueError("EXOTIC reports are limited to 5 MB")
    headers, rows = {}, []
    text = path.read_text(encoding="utf-8-sig")
    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith("#"):
            match = re.match(r"^#([A-Za-z0-9_/-]+)=(.*)$", line)
            if match:
                key, value = match.groups()
                if key in headers:
                    raise ValueError(f"Duplicate report header: {key}")
                headers[key] = value.strip()
            continue
        values = line.split(",")
        if len(values) not in {4, 5}:
            raise ValueError("Expected time, normalized flux, uncertainty, airmass and optional detrend columns")
        row = [number(value, "light-curve measurement") for value in values]
        if any(value <= 0 for value in row[:4]):
            raise ValueError("Times, fluxes, uncertainties and airmasses must be positive")
        rows.append(row[:4])
    if headers.get("TYPE", "").upper() != "EXOPLANET":
        raise ValueError("Upload an EXOTIC AAVSO_<planet>_<date>.txt report with #TYPE=EXOPLANET")
    if any(key not in headers for key in ("PRIORS-XC", "RESULTS-XC", "FILTER-XC")):
        raise ValueError("Report lacks refit metadata. Use the original EXOTIC report.")
    if headers.get("DATE_TYPE") != "BJD_TDB" or headers.get("MEASUREMENT_TYPE") != "Rnflux" or headers.get("DELIM") != ",":
        raise ValueError("This importer requires comma-separated BJD_TDB normalized-flux EXOTIC reports")
    planet = headers.get("EXOPLANET_NAME", "")
    if len(planet) > 80 or not planet_host(planet):
        raise ValueError("The report needs a valid full planet name")
    if not re.fullmatch(r"[A-Za-z0-9-]{2,16}", headers.get("OBSCODE", "")):
        raise ValueError("The report needs its original AAVSO observer code")
    if len(rows) < 10 or len(rows) > 100000:
        raise ValueError("The report needs between 10 and 100,000 measurements")
    if np.any(np.diff(np.array(rows)[:, 0]) <= 0):
        raise ValueError("Report times must be strictly increasing, without duplicates")
    try:
        priors = json.loads(headers["PRIORS-XC"])
        results = json.loads(headers["RESULTS-XC"])
        band = json.loads(headers["FILTER-XC"])
        comp = json.loads(headers.get("COMP_STAR-XC", "null"))
        def measure(block, key, uncertainty=False):
            value = number(block[key]["uncertainty" if uncertainty else "value"], key)
            if uncertainty and value <= 0:
                raise ValueError(f"The report needs a positive {key} uncertainty")
            return value
        orbital = {key: {"value": measure(priors, key), "uncertainty": measure(priors, key, True)} for key in ("Period", "Rp/R*", "a/R*", "inc")}
        orbital["ecc"] = {"value": measure(priors, "ecc")}
        orbital["Tc"] = {"value": measure(results, "Tc"), "uncertainty": measure(results, "Tc", True)}
        if not (orbital["Period"]["value"] > 0 and 0 < orbital["Rp/R*"]["value"] < 1 and orbital["a/R*"]["value"] > 1 and 0 < orbital["inc"]["value"] <= 90 and 0 <= orbital["ecc"]["value"] < 1):
            raise ValueError("Report orbital parameters are outside their physical ranges")
        bounds = [number(item["value"], "filter wavelength") for item in band["fwhm"]]
        if len(bounds) != 2 or not 200 <= bounds[0] < bounds[1] <= 4000:
            raise ValueError("The report needs filter wavelength bounds supported by EXOTIC (200–4000 nm)")
    except (KeyError, TypeError, json.JSONDecodeError):
        raise ValueError("Missing or malformed PRIORS-XC, RESULTS-XC or FILTER-XC metadata") from None
    if not re.fullmatch(r"[1-9]\d*x[1-9]\d*", headers.get("BINNING", "")) or headers.get("OBSTYPE") not in {"CCD", "DSLR"}:
        raise ValueError("The report needs valid camera type and binning")
    exposure = None
    try:
        value = number(headers.get("EXPOSURE_TIME"), "exposure")
        if value > 0:
            exposure = value
    except ValueError:
        pass
    secondary = [value.strip().upper() for value in headers.get("SECONDARY_OBSCODES", "").split(",") if value.strip()]
    if secondary and secondary[0].isdigit() and int(secondary[0]) == len(secondary)-1:
        secondary = secondary[1:]
    if any(not re.fullmatch(r"[A-Z0-9-]{2,16}", value) for value in secondary):
        raise ValueError("The report has invalid secondary observer codes")
    if not headers.get("FILTER") or len(headers["FILTER"]) > 80:
        raise ValueError("The report needs its original filter name")
    if comp is not None and not isinstance(comp, dict):
        raise ValueError("The report has malformed comparison-star metadata")
    return {"revision": hashlib.sha256(path.read_bytes()).hexdigest(), "planet_name": planet,
            "host_star": planet_host(planet), "observer_code": headers["OBSCODE"].upper(),
            "filter_name": headers.get("FILTER", ""), "filter_min_nm": bounds[0], "filter_max_nm": bounds[1],
            "camera": headers["OBSTYPE"], "pixel_binning": headers["BINNING"], "exposure": exposure,
            "secondary_observer_codes": ",".join(secondary),
            "comp_star": comp, "orbital": orbital, "rows": rows,
            "observed_at": Time(rows[0][0], format="jd", scale="tdb").utc.isot[:10]}


def query_stellar(planet):
    quoted = planet.replace("'", "''")
    query = f"select {','.join(STELLAR_KEYS)} from pscomppars where pl_name='{quoted}'"
    response = requests.get("https://exoplanetarchive.ipac.caltech.edu/TAP/sync", params={"query": query, "format": "json"}, timeout=20)
    response.raise_for_status()
    rows = response.json()
    if rows == []:
        identity = resolve_planet_coordinates(planet)
        if identity and identity["planet_name"] != planet:
            return query_stellar(identity["planet_name"])
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError("NASA has no unique stellar parameters for this planet")
    values = {}
    for key in STELLAR_KEYS:
        try:
            value = number(rows[0].get(key), key)
            values[key] = abs(value) if "err" in key else value
        except ValueError:
            values[key] = None
    return values


def inspect_report(path, root, refresh=False):
    parsed = parse_report(path)
    cached = root / "report-review.json"
    if not refresh and cached.exists():
        review = json.loads(cached.read_text())
        if review.get("revision") == parsed["revision"]:
            return review
    warnings = ["EXOTIC will refit the saved normalized flux and recompute limb darkening from the reviewed stellar parameters. Results may differ from the original fit.",
                "The report does not record observatory coordinates or original image dimensions. Confirm them from the observation records."]
    try:
        stellar = query_stellar(parsed["planet_name"])
        stellar_source = "NASA Exoplanet Archive pscomppars; review all values and uncertainties"
    except (requests.RequestException, ValueError, TypeError):
        stellar = {key: None for key in STELLAR_KEYS}
        stellar_source = "NASA lookup unavailable; enter verified stellar parameters"
        warnings.append(stellar_source)
    review = {key: value for key, value in parsed.items() if key not in {"rows", "comp_star"}}
    times = [row[0] for row in parsed["rows"]]
    review.update(start_bjd=min(times), end_bjd=max(times))
    review.update(stellar=stellar, stellar_source=stellar_source, points=len(parsed["rows"]), warnings=warnings,
                  omega=0 if parsed["orbital"]["ecc"]["value"] == 0 else None)
    cached.write_text(json.dumps(review, allow_nan=False))
    return review


def prepare_refit(path, root, observer_code, settings: RefitSettings):
    parsed = parse_report(path)
    if settings.revision != parsed["revision"]:
        raise ValueError("The report changed. Reload its review")
    if observer_code != parsed["observer_code"]:
        raise ValueError("Sign into the AAVSO account matching this report's observer code before refitting")
    output = root / "output"
    output.mkdir(parents=True, exist_ok=True)
    # A private normalized input copy strips headers/free text and the fitted
    # detrending column. EXOTIC receives original times/flux/error/airmass.
    curve = root / "refit-input.txt"
    np.savetxt(curve, np.array(parsed["rows"]), delimiter=",", fmt="%.17g")
    orbital = parsed["orbital"]
    pp = {"Planet Name": parsed["planet_name"], "Host Star Name": parsed["host_star"],
          "Target Star RA": settings.stellar["ra"], "Target Star Dec": settings.stellar["dec"],
          "Argument of Periastron (deg)": settings.omega, "Orbital Eccentricity (0 if null)": orbital["ecc"]["value"]}
    for key, label, unc in (("Period", "Orbital Period (days)", "Orbital Period Uncertainty"),
                            ("Rp/R*", "Ratio of Planet to Stellar Radius (Rp/Rs)", "Ratio of Planet to Stellar Radius (Rp/Rs) Uncertainty"),
                            ("a/R*", "Ratio of Distance to Stellar Radius (a/Rs)", "Ratio of Distance to Stellar Radius (a/Rs) Uncertainty"),
                            ("inc", "Orbital Inclination (deg)", "Orbital Inclination (deg) Uncertainty"),
                            ("Tc", "Published Mid-Transit Time (BJD-UTC)", "Mid-Transit Time Uncertainty")):
        pp[label], pp[unc] = orbital[key]["value"], orbital[key]["uncertainty"]
    notes = ""
    if settings.mid_transit is not None:
        # EXOTIC searches around its mid-transit prior. An observer may start that search from a published
        # time inside these measurements; the fit, and every other prior, is unchanged.
        times = [row[0] for row in parsed["rows"]]
        if not min(times) <= settings.mid_transit <= max(times):
            raise ValueError("The mid-transit time must fall within this light curve.")
        pp["Published Mid-Transit Time (BJD-UTC)"], pp["Mid-Transit Time Uncertainty"] = settings.mid_transit, settings.mid_transit_uncertainty
        notes = (f" Mid-transit prior set by the observer to {settings.mid_transit:.6f} +/- {settings.mid_transit_uncertainty:.6f} BJD_TDB"
                 f" ({settings.mid_transit_source}); all other priors as in the original report.")
    for key, label in (("st_teff", "Star Effective Temperature (K)"), ("st_met", "Star Metallicity ([FE/H])"), ("st_logg", "Star Surface Gravity (log(g))")):
        pp[label] = settings.stellar[key]
        for suffix, sign in (("err1", "+"), ("err2", "-")):
            pp[label.replace(" (K)", "").replace(" ([FE/H])", "").replace(" (log(g))", "") + f" ({sign}) Uncertainty"] = settings.stellar[key+suffix]
    initialization = {"user_info": {"Directory to Save Plots": str(output), "Directory of Flats": None, "Directory of Darks": None, "Directory of Biases": None,
        "AAVSO Observer Code (blank if none)": observer_code, "Secondary Observer Codes (blank if none)": parsed["secondary_observer_codes"],
        "Observation date": parsed["observed_at"], "Obs. Latitude": f"{settings.latitude:+.6f}", "Obs. Longitude": f"{settings.longitude:+.6f}",
        "Obs. Elevation (meters)": settings.elevation, "Camera Type (CCD or DSLR)": parsed["camera"], "Pixel Binning": parsed["pixel_binning"],
        "Filter Name (aavso.org/filters)": "Custom", "Observing Notes": f"Refit of an existing EXOTIC report with Exoplanet World; photometry not repeated. Original filter: {parsed['filter_name']}; original measured wavelength bounds retained." + notes,
        "Add Comparison Stars from AAVSO? (y/n)": "n"}, "planetary_parameters": pp,
        "optional_info": {"Pre-reduced File:": str(curve), "Pre-reduced File Time Format (BJD_TDB, JD_UTC, MJD_UTC)": "BJD_TDB",
        "Pre-reduced File Units of Flux (flux, magnitude, millimagnitude)": "flux", "Exposure Time (s)": settings.exposure,
        "Comparison Star used in Photometry (leave blank if none)": parsed["comp_star"] or {},
        "Filter Minimum Wavelength (nm)": parsed["filter_min_nm"], "Filter Maximum Wavelength (nm)": parsed["filter_max_nm"]}}
    inits = root / "inits.json"
    inits.write_text(json.dumps(initialization, allow_nan=False))
    header = fits.Header({"TELESCOP": settings.telescope, "OBSERVAT": settings.observatory})
    _, _, instrument = settings_from_header(header)
    setup = {"telescope": settings.telescope, "observatory": settings.observatory, "instrument": instrument,
             "latitude": settings.latitude, "longitude": settings.longitude, "elevation": settings.elevation,
             "filter": parsed["filter_name"], "width": settings.width, "height": settings.height}
    (root / "observing-setup.json").write_text(json.dumps(setup))
    (root / "refit-manifest.json").write_text(json.dumps({"source_sha256": parsed["revision"], "source_observer_code": parsed["observer_code"], "source_filter": parsed["filter_name"], "source_filter_bounds_nm": [parsed["filter_min_nm"], parsed["filter_max_nm"]], "settings": settings.model_dump(),
        "mode": "EXOTIC -pre -ov", "time_scale": "BJD_TDB", "orbital_source": "report priors; observer-supplied mid-transit prior" if settings.mid_transit is not None else "report priors; fitted Tc initializes the new fit", "stellar_source": "reviewed parameters; limb darkening recomputed"}))
    return ObservationMetadata(target=parsed["planet_name"], telescope=settings.telescope, observed_at=parsed["observed_at"], frame_count=len(parsed["rows"]), initialization_path=str(inits))
