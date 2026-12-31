"""conservative fits autofill with provenance"""
import math
import re
from .catalog_targets import planet_catalog_key, planet_host
from .image_scale import image_scale

NASA_PARAMETERS = "https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/how-to-submit-your-data/"
EXOTIC_FILTERS = "https://github.com/rzellem/EXOTIC/blob/main/exotic/api/filters.py"
SETTINGS_VERSION = 8


def settings_from_header(header):
    settings = {"planet_name": "", "pixel_binning": "", "filter_name": "",
                "latitude": None, "longitude": None, "elevation": None,
                "filter_min_nm": None, "filter_max_nm": None, "pixel_scale": None}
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

    if (scale := image_scale(header)) is not None:
        assign("pixel_scale", scale, "header", "FITS image scale or celestial WCS")

    _, telescope = read(("TELESCOP",))
    _, observatory = read(("OBSERVAT",))
    _, creator = read(("CREATOR",))
    telescope = str(telescope or "").lower()
    observatory = str(observatory or "").lower()
    micro = "microobservatory" in str(creator or "").lower() or "microobservatory" in telescope or telescope in {"cecilia", "donald", "ben", "ed", "annie"}
    #observatory name alone does not identify camera
    luke = telescope == "luke"
    #no arizona defaults for other sites
    whipple = micro and ("whipple" in observatory or (telescope == "cecilia" and not observatory))
    profile = (31.68, -110.88, 1268) if whipple else (34.38, -117.68, 2292) if luke and ("table mountain" in observatory or not observatory) else None

    key, value = read(("OBJECT", "OBJNAME", "TARGET", "TARGNAME"))
    from . import noirlab_metadata
    #noirlab records catalog host pointed at
    pointed = str(header.get("NLHOST", "")).strip() if noirlab_metadata.is_noirlab(header) else ""
    if value is not None or pointed:
        name = str(value if value is not None else "").strip()
        from . import eso_metadata
        if eso_metadata.is_speculoos(header):
            #speculoos labels prefix the target
            name = re.sub(r"^ch[_\s]+", "", name, flags=re.I)
            name = re.sub(r"(?<=\d)([B-Z])$", lambda letter: letter[1].lower(), name)
        name = re.sub(r"[_\s]+", " ", name)
        #field center labels mean offset pointing
        name = re.sub(r" (?:field cent(?:er|re)|fld\d+)$", "", name, flags=re.I)
        name = re.sub(r"(?<=\d)([b-z])$", r" \1", name)
        label = f"FITS {key}: {value}" if key is not None else "No FITS OBJECT"
        #field labels can end in filters
        host = planet_host(name)
        filter_suffix = str(header.get("FILTER2", "")).strip().lower()
        field_filter = (pointed and host and name.endswith(" " + filter_suffix)
                        and planet_catalog_key(host) != planet_catalog_key(pointed))
        if host and not field_filter:
            assign("planet_name", name, "header", f"FITS {key}")
        elif pointed:
            assign("planet_name", pointed, "missing", f"{label}; the telescope pointed at {pointed}; select the planet")
        else:
            assign("planet_name", name, "missing", f"{label}; select the full planet designation; a host or stellar component does not identify a planet")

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
        if str(header.get("ORIGIN", "")).strip().upper() == "LCOGT":
            from .lco_filters import filter_profile, filter_review_note
            profile_header = {**dict(header), "FILTER": str(value)}
            profile = filter_profile(profile_header)
            if profile:
                assign("filter_name", profile["name"], "header", f"FITS {key}: {value}", profile["source"])
                sources["filter_name"]["aliases"] = profile["aliases"]
                for name, bound in zip(("filter_min_nm", "filter_max_nm"), profile["bounds_nm"]):
                    assign(name, bound, "assumed", profile["basis"] + "; confirm for this dataset", profile["source"])
            else:
                assign("filter_name", str(value), "missing", filter_review_note(profile_header))
        elif micro and str(value).lower() in {"cv", "clear", "none", "open"}:
            assign("filter_name", "MObs CV", "assumed", f"FITS {key}: {value}; mapped to EXOTIC MObs CV", EXOTIC_FILTERS)
        else:
            assign("filter_name", str(value), "header", f"FITS {key}")
    from .liverpool_metadata import is_liverpool, filter_profile, SITE_SOURCE
    if is_liverpool(header):
        for name, value in (("latitude", 28.7624), ("longitude", -17.8792), ("elevation", 2363)):
            assign(name, value, "assumed", "Liverpool Telescope WGS84 site; confirm for this dataset", SITE_SOURCE)
        profile = filter_profile(header)
        if profile:
            assign("filter_name", profile["name"], "header", "FITS filter configuration and verified instrument era", profile["source"])
            for name, bound in zip(("filter_min_nm", "filter_max_nm"), profile["bounds_nm"]):
                assign(name, bound, "assumed", profile["basis"] + "; confirm for this dataset", profile["source"])
        else:
            assign("filter_name", str(header.get("FILTER1", "")), "missing", "This Liverpool filter configuration is not verified yet")
        return settings, sources, "liverpool"
    from . import eso_metadata
    if eso_metadata.is_speculoos(header):
        site = eso_metadata.observing_site()
        for name in ("latitude", "longitude", "elevation"):
            assign(name, site[name], "assumed", "SPECULOOS-South site; confirm for this dataset", eso_metadata.DELREZ_2018)
        profile = eso_metadata.filter_profile(header)
        if profile:
            assign("filter_name", profile["name"], "header", f"FITS FILTER: {profile['archive_filter']}", profile["source"])
            sources["filter_name"]["aliases"] = profile["aliases"]
            for name, bound in zip(("filter_min_nm", "filter_max_nm"), profile["bounds_nm"]):
                assign(name, bound, "assumed", profile["basis"] + "; confirm for this dataset", profile["source"])
        else:
            assign("filter_name", str(header.get("FILTER", "")), "missing", eso_metadata.FILTER_ERROR)
        return settings, sources, "eso"
    from . import noirlab_metadata
    if noirlab_metadata.is_noirlab(header):
        place = noirlab_metadata.site(header)
        for name in ("latitude", "longitude", "elevation"):
            assign(name, place[name], "assumed", f"{place['name']} site; confirm for this dataset", place["source"])
        profile = noirlab_metadata.filter_profile(header)
        if profile:
            assign("filter_name", profile["name"], "header", f"FITS filter: {profile['archive_filter']}", profile["source"])
            sources["filter_name"]["aliases"] = profile["aliases"]
            for name, bound in zip(("filter_min_nm", "filter_max_nm"), profile["bounds_nm"]):
                assign(name, bound, "assumed", profile["basis"] + "; confirm for this dataset", profile["source"])
        else:
            assign("filter_name", noirlab_metadata.filter_label(header), "missing", noirlab_metadata.FILTER_ERROR)
        return settings, sources, "noirlab"
    return settings, sources, "micro" if micro else "table" if luke else None


def target_metadata(headers):
    """keep target evidence apart from chosen planet"""
    from collections import Counter
    values = Counter()
    for header in headers:
        for key in ("OBJECT", "OBJNAME", "TARGET", "TARGNAME", "GROUPID", "OBSID", "REQNAME"):
            value = str(header.get(key, "")).strip()
            if value and len(value) <= 260 and not any(ord(char) < 32 for char in value):
                values[key, value] += 1
    return [{"key": key, "value": value, "count": count} for (key, value), count in values.most_common(128)]
