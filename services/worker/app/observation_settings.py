"""Conservative FITS autofill with explicit provenance for every setting."""
import math
import re
from .catalog_targets import planet_host

NASA_PARAMETERS = "https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/how-to-submit-your-data/"
EXOTIC_FILTERS = "https://github.com/rzellem/EXOTIC/blob/main/exotic/api/filters.py"


def settings_from_header(header):
    settings = {"planet_name": "", "pixel_binning": "", "filter_name": "",
                "latitude": None, "longitude": None, "elevation": None,
                "filter_min_nm": None, "filter_max_nm": None}
    sources = {key: {"kind": "missing", "detail": "Not in FITS header"} for key in settings}

    def read(keys):
        for key in keys:
            value = header.get(key)
            if value is not None and str(value).strip():
                return key, value.strip() if isinstance(value, str) else value
        return None, None

    def assign(name, value, kind, detail, url=None):
        settings[name] = value
        sources[name] = {"kind": kind, "detail": detail, **({"url": url} if url else {})}

    _, telescope = read(("TELESCOP",))
    _, observatory = read(("OBSERVAT",))
    _, creator = read(("CREATOR",))
    telescope = str(telescope or "").lower()
    observatory = str(observatory or "").lower()
    micro = "microobservatory" in str(creator or "").lower() or "microobservatory" in telescope or telescope in {"cecilia", "donald", "ben", "ed", "annie"}
    # An observatory name alone does not identify a camera or its binning/filter.
    luke = telescope == "luke"
    # Do not apply Arizona defaults to other MicroObservatory locations.
    whipple = micro and ("whipple" in observatory or (telescope == "cecilia" and not observatory))
    profile = (31.68, -110.88, 1268) if whipple else (34.38, -117.68, 2292) if luke and ("table mountain" in observatory or not observatory) else None

    key, value = read(("OBJECT", "OBJNAME", "TARGET"))
    if value is not None:
        name = re.sub(r"[_\s]+", " ", str(value).strip())
        name = re.sub(r"(?<=\d)([b-z])$", r" \1", name)
        if planet_host(name):
            assign("planet_name", name, "header", f"FITS {key}")
        else:
            assign("planet_name", name, "missing", f"FITS {key}: {value}; select the full planet designation; a host or stellar component does not identify a planet")

    for index, (name, keys, limits) in enumerate((
        ("latitude", ("LATITUDE", "SITELAT", "LAT"), (-90, 90)),
        ("longitude", ("LONGITUD", "LONGITUDE", "SITELONG", "LONG"), (-180, 180)),
        ("elevation", ("HEIGHT", "ELEVATION", "SITEELEV", "ALT-OBS"), (-500, 10000)),
    )):
        key, value = read(keys)
        if key is not None:
            try:
                number = float(value)
                if not math.isfinite(number) or not limits[0] <= number <= limits[1]:
                    raise ValueError()
            except (TypeError, ValueError):
                sources[name] = {"kind": "missing", "detail": f"Invalid FITS {key}; enter a verified value"}
                continue
            if name == "longitude" and key == "LONGITUD" and micro and whipple and number > 0:
                assign(name, -number, "assumed", f"FITS {key}: {value}; interpreted as west longitude", NASA_PARAMETERS)
            else:
                assign(name, number, "header", f"FITS {key}")
        elif profile is not None:
            assign(name, profile[index], "assumed", "NASA observatory default; confirm for this dataset", NASA_PARAMETERS)

    bx_key, bx = read(("XBINNING", "CCDXBIN"))
    by_key, by = read(("YBINNING", "CCDYBIN"))
    sum_key, bin_sum = read(("CCDSUM",))
    if bx_key or by_key or sum_key:
        try:
            bins = [float(bx), float(by)] if bx_key or by_key else [float(part) for part in re.split(r"[x\s]+", str(bin_sum).strip())]
            if len(bins) != 2 or any(not math.isfinite(n) or n < 1 or not n.is_integer() for n in bins):
                raise ValueError()
            assign("pixel_binning", f"{int(bins[0])}x{int(bins[1])}", "header", f"FITS {bx_key}/{by_key}" if bx_key or by_key else "FITS CCDSUM")
        except (TypeError, ValueError):
            sources["pixel_binning"] = {"kind": "missing", "detail": "Invalid or incomplete FITS binning; enter a verified value"}
    elif micro:
        assign("pixel_binning", "2x2", "assumed", "MicroObservatory default; binning not specified in the FITS header")

    key, value = read(("FILTER", "FILT"))
    if value is not None:
        if micro and str(value).lower() in {"cv", "clear", "none", "open"}:
            assign("filter_name", "MObs CV", "assumed", f"FITS {key}: {value}; mapped to EXOTIC MObs CV", EXOTIC_FILTERS)
        else:
            lco_filters = {"V": "Johnson V", "up": "Sloan u", "gp": "Sloan g", "rp": "Sloan r", "ip": "Sloan i", "zs": "PanSTARRS z-short", "Y": "PanSTARRS Y", "w": "PanSTARRS w"}
            mapped = lco_filters.get(str(value)) if str(header.get("ORIGIN", "")).upper() == "LCOGT" else None
            assign("filter_name", mapped or str(value), "header", f"FITS {key}: {value}" if mapped else f"FITS {key}")
            if mapped == "Johnson V":
                from exotic.api.filters import fwhm
                for name, bound in zip(("filter_min_nm", "filter_max_nm"), fwhm[mapped]["fwhm"]):
                    assign(name, float(bound), "assumed", "EXOTIC Johnson V passband, matching LCO Bessell V FWHM", EXOTIC_FILTERS)
    # Custom bounds require an identified camera and published passband, not a
    # filter name alone. MuSCAT Na_D is a 6.2 nm filter, not the Na doublet width.
    from .observing_setup import muscat_bandpass, PROFILES
    bounds = muscat_bandpass(header)
    if bounds:
        for name, number in zip(("filter_min_nm", "filter_max_nm"), bounds):
            assign(name, number, "assumed", "LCO MuSCAT documented center +/- half-width; confirm for this dataset", PROFILES["narrowband_source"])
    return settings, sources, "micro" if micro else "table" if luke else None
