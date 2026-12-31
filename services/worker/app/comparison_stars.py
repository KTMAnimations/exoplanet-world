"""comparison star suggestions adapted from transitlab"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import time
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock

import astropy.units as u
import numpy as np
import requests
from astropy.coordinates import SkyCoord, search_around_sky
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS

from .astrometry import PlateSolver, plate_solver, solved_columns
from .calibration import calibrate_reference, read_image
from .color_camera import read_identification_image

IRSA_GAIA = "https://irsa.ipac.caltech.edu/TAP/sync"
GAIA = ("https://gea.esac.esa.int/tap-server/tap/sync", IRSA_GAIA, "https://gaia.ari.uni-heidelberg.de/tap/sync")
#ask down gaia archive last
GAIA_FAILURE_PAUSE = 600
GAIA_COLUMNS = {"source_id", "ra", "dec", "phot_g_mean_mag", "bp_rp", "ruwe", "phot_g_mean_flux_over_error",
                "phot_variable_flag", "pmra", "pmdec", "ref_epoch"}
GAIA_CACHE_SECONDS = 600
GAIA_CACHE_FIELDS = 4
GAIA_CACHE_BYTES = 512_000
CATALOG_LIMIT = 5_000_000
_gaia_failures: dict[str, float] = {}
_gaia_queries: OrderedDict[str, tuple[float, str]] = OrderedDict()
_gaia_lock = Lock()


def gaia_endpoints(now: float | None = None) -> list[str]:
    now = time.monotonic() if now is None else now
    with _gaia_lock:
        return sorted(GAIA, key=lambda endpoint: now - _gaia_failures.get(endpoint, -math.inf) < GAIA_FAILURE_PAUSE)


BANDS = {"v": "V", "johnsonv": "V", "b": "B", "johnsonb": "B", "r": "Rc",
         "rc": "Rc", "cousinsr": "Rc", "cousinsrc": "Rc", "i": "Ic", "ic": "Ic",
         "cousinsi": "Ic", "cousinsic": "Ic"}


def number(value, default=None):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def coordinate(ra, dec) -> SkyCoord:
    #decimal ra is degrees, sexagesimal is hours
    unit = u.hourangle if isinstance(ra, str) and re.search(r"[:h\s]", ra.strip()) else u.deg
    return SkyCoord(ra, dec, unit=(unit, u.deg))


def band_for_filter(name: str) -> str | None:
    if name.strip() in {"v", "b", "r", "i"}:
        return None  #case sensitive non johnson cousins ids
    return BANDS.get(re.sub(r"[\s_'-]", "", name.lower()))


def download(url: str, *, params=None, data=None, event: Event) -> str:
    if event.is_set():
        raise InterruptedError
    with requests.request("POST" if data else "GET", url, params=params, data=data,
                          timeout=(5, 20), stream=True) as response:
        response.raise_for_status()
        if response.status_code != 200 or "Content-Range" in response.headers:
            raise ValueError("Incomplete catalog response.")
        length = response.headers.get("Content-Length")
        if int(length or 0) > CATALOG_LIMIT:
            raise ValueError("Catalog response exceeds the field limit.")
        chunks, size = [], 0
        for chunk in response.iter_content(8192):
            if event.is_set():
                raise InterruptedError
            size += len(chunk)
            if size > CATALOG_LIMIT:
                raise ValueError("Catalog response exceeds the field limit.")
            chunks.append(chunk)
        if event.is_set():
            raise InterruptedError
        encoding = response.headers.get("Content-Encoding", "").lower()
        if length is not None and encoding in {"", "identity"} and size != int(length):
            raise ValueError("Incomplete catalog response.")
        return b"".join(chunks).decode("utf-8-sig")


def _gaia_rows(result: str, event: Event) -> list[dict]:
    reader = csv.reader(io.StringIO(result.removeprefix("\ufeff")), strict=True)
    columns = [name.strip().lower() for name in next(reader, [])]
    if len(columns) != len(GAIA_COLUMNS) or set(columns) != GAIA_COLUMNS:
        raise ValueError("Invalid Gaia catalog columns.")
    rows = []
    for fields in reader:
        if event.is_set():
            raise InterruptedError
        if not fields:
            continue
        if len(fields) != len(columns) or len(rows) >= 2000:
            raise ValueError("Invalid Gaia catalog row.")
        row = dict(zip(columns, fields))
        ra, dec = number(row["ra"]), number(row["dec"])
        if (not re.fullmatch(r"[0-9]{1,19}", row["source_id"]) or ra is None or not 0 <= ra < 360
                or dec is None or not -90 <= dec <= 90 or number(row["phot_g_mean_mag"]) is None):
            raise ValueError("Invalid Gaia catalog star.")
        rows.append(row)
    if event.is_set():
        raise InterruptedError
    return rows


class GaiaUnavailable(ValueError):
    """all catalog mirrors failed"""


def _gaia_query(center, radius, *, deep=False):
    return f"""SELECT TOP 2000 source_id,ra,dec,phot_g_mean_mag,bp_rp,ruwe,
        phot_g_mean_flux_over_error,phot_variable_flag,pmra,pmdec,ref_epoch
        FROM gaiadr3.gaia_source WHERE CONTAINS(POINT('ICRS',ra,dec),
        CIRCLE('ICRS',{center.ra.deg:.8f},{center.dec.deg:.8f},{radius:.8f}))=1
        AND phot_g_mean_mag<{21 if deep else 17} ORDER BY phot_g_mean_mag ASC"""


def _gaia_form(endpoint, query):
    #same release with different table naming
    statement = query.replace("gaiadr3.gaia_source", "gaia_dr3_source") if endpoint == IRSA_GAIA else query
    return {"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "MAXREC": "2000", "QUERY": statement}


def query_gaia(center: SkyCoord, radius: float, event: Event, *, deep=False) -> list[dict]:
    if event.is_set():
        raise InterruptedError
    query = _gaia_query(center, radius, deep=deep)
    with _gaia_lock:
        saved = _gaia_queries.pop(query, None)
        if saved and time.monotonic() - saved[0] < GAIA_CACHE_SECONDS:
            _gaia_queries[query] = saved
        else:
            saved = None
    if saved:
        #each caller gets independent rows
        return _gaia_rows(saved[1], event)
    for endpoint in gaia_endpoints():
        if event.is_set():
            raise InterruptedError
        try:
            result = download(endpoint, data=_gaia_form(endpoint, query), event=event)
            rows = _gaia_rows(result, event)
            with _gaia_lock:
                _gaia_failures.pop(endpoint, None)
                if rows and len(result) <= GAIA_CACHE_BYTES and result.isascii():
                    _gaia_queries[query] = (time.monotonic(), result)
                    while len(_gaia_queries) > GAIA_CACHE_FIELDS:
                        _gaia_queries.popitem(last=False)
            return rows
        #try next mirror if csv fails
        except (requests.RequestException, ValueError, csv.Error):
            if event.is_set():
                raise InterruptedError from None
            with _gaia_lock:
                _gaia_failures[endpoint] = time.monotonic()
    raise GaiaUnavailable("Gaia catalog lookup is unavailable.")


def query_vsp(center: SkyCoord, radius: float, band: str | None, event: Event) -> list[dict]:
    chart = json.loads(download("https://apps.aavso.org/vsp/api/chart/", params={
        "ra": center.ra.deg, "dec": center.dec.deg, "fov": min(600, max(10, radius * 120)),
        "maglimit": 17, "format": "json"}, event=event))
    stars = []
    for entry in chart.get("photometry", []):
        try:
            sky = coordinate(entry["ra"], entry["dec"])
            photometry = next((b for b in entry.get("bands", []) if b.get("band") == band), {})
            if band and number(photometry.get("mag")) is None:
                continue
            stars.append({"ra": float(sky.ra.deg), "dec": float(sky.dec.deg), "source": "AAVSO",
                          "label": str(entry.get("label", entry.get("auid", "AAVSO")))[:32],
                          "magnitude": number(photometry.get("mag")), "magnitude_band": band})
        except (KeyError, TypeError, ValueError):
            continue
    return stars


def query_variables(center: SkyCoord, radius: float, event: Event) -> list[SkyCoord]:
    payload = json.loads(download("https://vsx.aavso.org/index.php", params={"view": "api.list",
        "ra": center.ra.deg, "dec": center.dec.deg, "radius": radius, "tomag": 20, "format": "json"}, event=event))
    objects = payload.get("VSXObjects") if isinstance(payload, dict) else None
    #empty fields return an empty list
    entries = objects.get("VSXObject") if isinstance(objects, dict) else objects
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        raise ValueError("Invalid VSX catalog response")
    result = []
    for star in entries:
        try:
            result.append(coordinate(star["RA2000"], star["Declination2000"]))
        except (KeyError, ValueError, TypeError):
            continue
    return result


def saturation_limit(header) -> float | None:
    explicit = number(header.get("SATURATE"))
    if explicit and explicit > 0:
        return explicit
    #nasa linearity limit is 4095 adu
    telescope = str(header.get("TELESCOP", "")).strip().lower()
    creator = str(header.get("CREATOR", "")).lower()
    micro = "microobservatory" in creator or telescope in {"cecilia", "donald", "ben", "ed", "annie"}
    main_camera = str(header.get("INSTRUME", "main")).strip().lower() == "main"
    if micro and main_camera and not header.get("BAYERPAT") and (header.get("NAXIS1"), header.get("NAXIS2")) == (650, 500):
        return 4095.
    bits = header.get("BITPIX", -32)
    if bits in {8, 16, 32}:
        maximum = 255 if bits == 8 else 2 ** (bits - 1) - 1
        return .90 * (maximum * number(header.get("BSCALE"), 1) + number(header.get("BZERO"), 0))
    return None


def _positions(entries):
    return SkyCoord([row["ra"] if "ra" in row else row["sky"].ra.deg for row in entries],
                    [row["dec"] if "dec" in row else row["sky"].dec.deg for row in entries], unit=u.deg)


def _matches(positions, reference, limit, event):
    #nan coordinates never count as matches
    finite = np.isfinite(positions.ra.deg) & np.isfinite(positions.dec.deg)
    valid = np.flatnonzero(np.isfinite(reference.ra.deg) & np.isfinite(reference.dec.deg))
    if len(valid) != len(reference):
        reference = reference[valid]
    #bound pairs even for coincident stars
    batch = max(1, min(512, 131072 // max(1, len(reference))))
    for start in range(0, len(positions), batch):
        if event.is_set():
            raise InterruptedError
        stop = min(start + batch, len(positions))
        indices = np.flatnonzero(finite[start:stop]) + start
        #apply exact angular cutoff after lookup
        first, second, separation, _ = search_around_sky(positions[indices], reference, (limit + 1e-6) * u.arcsec)
        if event.is_set():
            raise InterruptedError
        distances = separation.arcsec
        near = distances < limit
        yield start, stop, indices[first[near]], valid[second[near]], distances[near]


def _nearby(positions, reference, limit, event, *, minimum=None):
    found = np.zeros(len(positions), dtype=bool)
    if reference is not None and len(reference):
        for _, _, indices, _, distances in _matches(positions, reference, limit, event):
            found[indices if minimum is None else indices[distances > minimum]] = True
    return found


def append_gaia_candidates(catalog, candidates, target_mag, event):
    """keep first match within five arcseconds"""
    if event.is_set():
        raise InterruptedError
    if not catalog:
        return
    initial_count = len(candidates)
    positions = _positions([*candidates, *catalog])
    accepted = set(range(initial_count))
    for start, stop, indices, matches, _ in _matches(positions[initial_count:], positions, 5, event):
        earlier = defaultdict(list)
        for index, other in zip(indices, matches):
            if other < initial_count + index:
                earlier[index].append(other)
        for index in range(start, stop):
            if event.is_set():
                raise InterruptedError
            if not accepted.isdisjoint(earlier.get(index, ())):
                continue
            entry = catalog[index]
            magnitude = number(entry.get("phot_g_mean_mag"))
            candidates.append({**entry, "source": "Gaia", "label": "Gaia " + str(entry["source_id"])[-8:],
                               "magnitude": magnitude, "magnitude_band": "Gaia G"})
            accepted.add(initial_count + index)


def measure_star(data: np.ndarray, x: float, y: float, *, saturation=None, raw=None, min_snr=25) -> dict:
    """local centroid, sky noise, snr and moments"""
    height, width = data.shape
    ix, iy = round(x), round(y)
    if ix < 20 or iy < 20 or ix >= width - 20 or iy >= height - 20:
        raise ValueError("too close to the image edge")
    patch = data[iy - 18:iy + 19, ix - 18:ix + 19]
    yy, xx = np.mgrid[-18:19, -18:19]
    radius = np.hypot(xx, yy)
    sky = patch[(radius >= 12) & (radius <= 18)]
    sky = sky[np.isfinite(sky)]
    if sky.size < 30:
        raise ValueError("background cannot be measured")
    background = float(np.median(sky))
    noise = float(1.4826 * np.median(np.abs(sky - background)))
    noise = max(noise, .01)
    signal = patch - background
    weights = np.where((radius <= 5) & np.isfinite(signal) & (signal > 3 * noise), signal, 0)
    total = float(weights.sum())
    if total <= 0:
        raise ValueError("no detectable star")
    dx, dy = float((weights * xx).sum() / total), float((weights * yy).sum() / total)
    if np.hypot(dx, dy) > 3:
        raise ValueError("catalog position does not match a nearby star")
    sx = math.sqrt(float((weights * (xx - dx) ** 2).sum() / total))
    sy = math.sqrt(float((weights * (yy - dy) ** 2).sum() / total))
    fwhm = 2.355 * (sx + sy) / 2
    if fwhm < 1.5:
        raise ValueError("too narrow to be a reliable star; possible hot pixel")
    if min(sx, sy) <= 0 or max(sx, sy) / min(sx, sy) > 2:
        raise ValueError("elongated or blended star")
    aperture = np.hypot(xx - dx, yy - dy) <= min(10, max(3, 1.5 * fwhm))
    flux = float(np.nansum(signal[aperture]))
    snr = flux / math.sqrt(max(flux, 0) + int(aperture.sum()) * noise ** 2)
    if snr < min_snr:
        raise ValueError("too little signal for a comparison recommendation")
    peak = float(np.nanmax((raw if raw is not None else data)[iy - 3:iy + 4, ix - 3:ix + 4]))
    if saturation is not None and peak >= saturation:
        raise ValueError("saturated")
    #second peak test backs up neighbor check
    from scipy.ndimage import maximum_filter
    local_peaks = (signal == maximum_filter(signal, size=3)) & (signal > .4 * np.nanmax(signal[radius <= 5])) & (radius <= 7)
    if local_peaks.sum() > 1:
        raise ValueError("multiple nearby peaks; possible blend")
    return {"pixel": [round(ix + dx), round(iy + dy)], "fwhm": round(fwhm, 2),
            "snr": round(snr, 1), "flux": flux, "peak": peak}


def _brightest_image_peaks(data, left, right, event):
    """Find the 100 brightest 9x9 maxima, keeping scan order for ties."""
    from .image_analysis import ImageAnalysis
    if event.is_set():
        raise InterruptedError
    image = data[:, left:right]
    analysis = ImageAnalysis(image)
    if not analysis.finite.size:
        return []
    if image.dtype in (np.float64, np.uint16):
        sky, noise = analysis.sky
    else:
        #preserve original deviation precision
        sky = float(np.median(analysis.finite))
        noise = float(1.4826 * np.median(np.abs(analysis.finite - sky)))
    threshold = sky + 5 * max(.01, noise)
    valid = analysis.finite.size == image.size
    del analysis
    above = image > threshold
    if not valid:
        above &= np.isfinite(image)
    if image.dtype not in (np.float64, np.uint16) or np.count_nonzero(above) > 262144:
        from scipy.ndimage import maximum_filter
        pixels = np.where(np.isfinite(image), image, -np.inf)
        indices = np.flatnonzero((pixels == maximum_filter(pixels, size=9)) & (pixels > threshold))
        order = np.argsort(-pixels.ravel()[indices], kind="stable")[:100]
        yy, xx = np.divmod(indices[order], image.shape[1])
        return list(zip((xx + left).tolist(), yy.tolist()))
    #test only bright pixels in batches
    yy, xx = np.divmod(np.flatnonzero(above), image.shape[1])
    values = image[yy, xx].astype(np.float64, copy=False)
    order = np.argsort(-values, kind="stable")
    offsets = np.arange(-4, 5)
    peaks = []
    for start in range(0, order.size, 2048):
        if event.is_set():
            raise InterruptedError
        batch = order[start:start + 2048]
        rows = np.clip(yy[batch, None] + offsets, 0, image.shape[0] - 1)
        cols = np.clip(xx[batch, None] + offsets, 0, image.shape[1] - 1)
        patches = image[rows[:, :, None], cols[:, None, :]]
        if not valid:
            patches[~np.isfinite(patches)] = -np.inf
        maxima = batch[values[batch] == np.max(patches, axis=(1, 2))]
        peaks.extend(zip((xx[maxima] + left).tolist(), yy[maxima].tolist()))
        if len(peaks) >= 100:
            break
    return peaks[:100]


def image_candidates(data, wcs, known, event):
    """back up incomplete catalogs with image peaks"""
    left, right = solved_columns(wcs, data.shape[1])
    order = _brightest_image_peaks(data, left, right, event)
    points = [(x, y) for x, y in order if left + 22 <= x < right - 22 and 22 <= y < data.shape[0] - 22]
    if not points:
        return []
    positions = wcs.pixel_to_world(*zip(*points)).icrs
    matched = _nearby(positions, _positions(known) if known else None, 5, event)
    result = []
    for index, (x, y) in enumerate(points):
        if event.is_set():
            raise InterruptedError
        if matched[index]:
            continue
        result.append({"sky": positions[index], "source": "Image", "label": f"Image star {x}, {y}",
                       "magnitude": None, "magnitude_band": None})
        if len(result) == 30:
            break
    return result


def _comparison_field(wcs, left, right, height):
    center = wcs.pixel_to_world((left + right - 1) / 2, (height - 1) / 2).icrs
    corners = wcs.pixel_to_world([left, right - 1, left, right - 1], [0, 0, height - 1, height - 1]).icrs
    radius = float(center.separation(corners).deg.max()) * 1.1
    if not math.isfinite(radius) or not 0 < radius <= 5:
        raise ValueError("This field is too large for comparison-star suggestions. Select stars manually.")
    return center, radius


def warm_comparison_field(wcs, shape):
    """start one exact browser query during review"""
    warm = getattr(requests.sessions.Session.request, "warm_gaia", None)
    if warm is None:
        return
    height, width = shape
    query = _gaia_query(*_comparison_field(wcs, *solved_columns(wcs, width), height))
    with _gaia_lock:
        saved = _gaia_queries.get(query)
        if saved and time.monotonic() - saved[0] < GAIA_CACHE_SECONDS:
            return
    endpoint = gaia_endpoints()[0]
    warm(endpoint, _gaia_form(endpoint, query))


def recommend(data, raw, header, wcs, target, filter_name, method, event, progress) -> dict:
    from .soi_registration import SHAPE, eligible, row_burst
    height, width = data.shape
    soi = data.shape == SHAPE and eligible(header)
    left, right = solved_columns(wcs, width)
    if not left <= target[0] < right:
        return {"stars": [], "warnings": [], "rejected": [], "message": "Target is outside the solved detector. Select comparison stars manually."}
    center, radius = _comparison_field(wcs, left, right, height)
    target_sky = wcs.pixel_to_world(*target).icrs
    warnings, candidates, gaia = [], [], []
    band = band_for_filter(filter_name)
    if band is None:
        warnings.append("This filter has no exact catalog-band mapping. Catalog magnitudes will not be treated as measurements in your filter.")
    if method in {"gaia", "hybrid"}:
        progress("Querying Gaia DR3 for color, brightness and variability…")
        try:
            gaia = query_gaia(center, radius, event)
            if len(gaia) >= 2000:
                warnings.append("Gaia field query reached its 2,000-star limit; crowded-field screening may be incomplete.")
        except (requests.RequestException, ValueError):
            warnings.append("Gaia lookup failed; Gaia color and quality checks are unavailable.")
    if method in {"aavso", "hybrid"}:
        progress("Querying AAVSO comparison-star photometry…")
        try:
            candidates = query_vsp(center, radius, band, event)
        except (requests.RequestException, ValueError, TypeError):
            warnings.append("AAVSO comparison-star lookup is unavailable.")
    progress("Checking the known-variable catalog…")
    try:
        variables = query_variables(center, radius, event)
    except (requests.RequestException, ValueError, TypeError):
        variables = []
        warnings.append("VSX lookup failed. Known-variable screening is incomplete; check recommendations manually.")
    progress("Matching catalog stars in this field…")
    #apply gaia proper motion to observation date
    try:
        epoch = float(Time(header["DATE-OBS"]).jyear)
    except (KeyError, ValueError):
        epoch = None
        if gaia:
            warnings.append("Observation date is missing; Gaia proper-motion correction was skipped.")
    catalog = []
    for row in gaia:
        if event.is_set():
            raise InterruptedError
        ra, dec = number(row.get("ra")), number(row.get("dec"))
        if ra is None or dec is None:
            continue
        dt = epoch - number(row.get("ref_epoch"), 2016) if epoch else 0
        ra += number(row.get("pmra"), 0) * dt / (3_600_000 * max(.0001, math.cos(math.radians(dec))))
        dec += number(row.get("pmdec"), 0) * dt / 3_600_000
        if math.isfinite(ra) and -90 <= dec <= 90:
            catalog.append({**row, "ra": ra % 360, "dec": dec})
    catalog_sky = _positions(catalog) if catalog else None
    target_match = None
    if catalog_sky is not None:
        separations = target_sky.separation(catalog_sky).arcsec
        nearest = int(np.argmin(separations))
        if separations[nearest] <= 5:
            target_match = catalog[nearest]
    target_mag = number(target_match.get("phot_g_mean_mag")) if target_match else None
    target_color = number(target_match.get("bp_rp")) if target_match else None
    variable_sky = SkyCoord(variables) if variables else None
    for entry in candidates:
        if event.is_set():
            raise InterruptedError
        sky = coordinate(entry["ra"], entry["dec"])
        separations = sky.separation(catalog_sky).arcsec if catalog_sky is not None else []
        match = catalog[int(np.argmin(separations))] if len(separations) else None
        if match and min(separations) < 5:
            entry.update({key: match.get(key) for key in ("bp_rp", "ruwe", "phot_g_mean_mag", "phot_variable_flag")})
            entry.update(ra=match["ra"], dec=match["dec"])
    known = [*candidates, *catalog]
    append_gaia_candidates(catalog, candidates, target_mag, event)
    #catalog stars first, image detections fill in
    candidates.extend(image_candidates(data, wcs, known, event))
    limit = saturation_limit(header)
    if limit is None:
        warnings.append("Detector saturation limit is unavailable. Inspect recommended stars for saturation.")
    try:
        target_psf = measure_star(data, *target, raw=raw, saturation=limit)
        target_flux, target_fwhm = target_psf["flux"], target_psf["fwhm"]
    except ValueError:
        target_flux, target_fwhm = None, 3
        warnings.append("Target signal could not be validated. Confirm the target position and exposure before reduction.")
    progress(f"Measuring {len(candidates)} candidate stars in this frame…")
    accepted, rejected = [], []
    if candidates:
        positions = _positions(candidates)
        distorted = wcs.has_distortion
        if not distorted:
            xs, ys = wcs.world_to_pixel(positions)
        distances = center.separation(positions).deg
        variable = _nearby(positions, variable_sky, 5, event)
        neighbors = _nearby(positions, catalog_sky, 15, event, minimum=.5)
    for index, entry in enumerate(candidates):
        if event.is_set():
            raise InterruptedError
        #preserve individual distortion convergence
        x, y = wcs.world_to_pixel(positions[index]) if distorted else (xs[index], ys[index])
        if not np.isfinite([x, y]).all():
            rejected.append({"label": entry["label"], "reason": "outside the solved image"})
            continue
        pixel = [int(round(float(x))), int(round(float(y)))]
        if not (left <= pixel[0] < right and 0 <= pixel[1] < height):
            rejected.append({"label": entry["label"], "reason": "outside the solved image"})
            continue
        if np.linalg.norm(np.subtract(pixel, target)) < 6:
            rejected.append({"label": entry["label"], "reason": "target position"})
            continue
        if soi and entry["source"] == "Image" and row_burst(raw, pixel) and row_burst(data, pixel):
            rejected.append({"label": entry["label"], "reason": "single-row detector artifact"})
            continue
        notes = []
        flag = str(entry.get("phot_variable_flag", "")).upper()
        if flag == "VARIABLE" or variable[index]:
            notes.append("Known variable star")
        if np.hypot(x - target[0], y - target[1]) < max(12, 3 * target_fwhm):
            notes.append("Close to the target")
        if neighbors[index]:
            notes.append("Nearby catalog neighbor")
        if number(entry.get("ruwe"), 1) >= 1.4:
            notes.append("Gaia astrometric quality flag")
        if number(entry.get("phot_g_mean_flux_over_error"), 500) <= 200:
            notes.append("Low Gaia photometric signal")
        magnitude = entry.get("magnitude")
        if entry["source"] == "Gaia" and magnitude is not None and target_mag is not None and not target_mag - 2 <= magnitude <= target_mag + 3:
            notes.append("Catalog brightness differs from target")
        try:
            psf = measure_star(data, float(x), float(y), raw=raw, saturation=limit, min_snr=5)
        except ValueError as exc:
            if (soi and entry["source"] == "Image" and _column_streak(data, pixel)
                    and _column_streak(raw, pixel, original=True)):
                rejected.append({"label": entry["label"], "reason": "single-column detector artifact"})
                continue
            #keep catalog coords exotic can use
            if entry["source"] == "Image" and str(exc) in {
                "no detectable star", "too narrow to be a reliable star; possible hot pixel",
                "catalog position does not match a nearby star", "background cannot be measured",
                "too little signal for a comparison recommendation",
            }:
                rejected.append({"label": entry["label"], "reason": str(exc)})
                continue
            psf = {"pixel": pixel, "fwhm": None, "snr": None, "flux": None, "peak": None}
            notes.append(f"Preview measurement unavailable: {exc}")
        if not left <= psf["pixel"][0] < right:
            continue
        if np.linalg.norm(np.subtract(psf["pixel"], target)) < 6:
            rejected.append({"label": entry["label"], "reason": "target position"})
            continue
        color = number(entry.get("bp_rp"))
        color_score = max(0, 1 - abs(color - target_color) / .6) if color is not None and target_color is not None else .5
        snr = psf["snr"]
        brightness = min(psf["flux"], target_flux) / max(psf["flux"], target_flux) if psf["flux"] and target_flux else min(1, (snr or 0) / 200)
        centrality = max(0, 1 - float(distances[index]) / radius)
        score = .30 * color_score + .30 * brightness + .25 * min(1, (snr or 0) / 200) + .15 * centrality
        if entry["source"] == "AAVSO":
            score += .1
        if snr is not None and snr < 25:
            notes.append("Weak signal in preview measurement")
        #rank measured stars first, keep weaker options
        score -= 2 * bool(notes) + .05 * len(notes)
        accepted.append({"label": entry["label"], "source": entry["source"], **psf,
                         "magnitude": magnitude, "magnitude_band": entry.get("magnitude_band"),
                         "color": color, "score": round(score, 3),
                         "reasons": notes or ["Passes preview checks"]})
    accepted.sort(key=lambda entry: entry["score"], reverse=True)
    stars = []
    for entry in accepted:
        if any(np.linalg.norm(np.subtract(entry["pixel"], other["pixel"])) < 6 for other in stars):
            continue
        if len(stars) < 10:
            stars.append(entry)
        else:
            rejected.append({"label": entry["label"], "pixel": entry["pixel"], "reason": "Additional option; EXOTIC accepts up to ten comparisons"})
    if any(star["reasons"] != ["Passes preview checks"] for star in stars):
        warnings.append("Quality flags are advisory. Candidates with weaker or unmeasured signal were retained for EXOTIC to evaluate; review their notes.")
    if any(star["source"] == "Image" for star in stars):
        warnings.append("Some candidates were detected in the image without a catalog match. Catalog color and variability checks may be incomplete; review these stars before reduction.")
    return {"stars": stars, "warnings": warnings, "rejected": rejected[:100],
            "message": f"Suggested {len(stars)} comparison stars. Check them on the image before applying." if stars else
                "No distinct in-frame candidates found. Choose comparison stars manually.", "target_color": target_color}


def _column_streak(data, pixel, *, original=False):
    """verify an isolated illuminated detector column"""
    from .soi_registration import SHAPE
    x, y = pixel
    if (getattr(data, "shape", None) != SHAPE or not 0 <= x < SHAPE[1] or not 10 <= x % 512 < 502
            or not 20 <= y < SHAPE[0] - 20):
        return False
    stamp = np.asarray(data[y-20:y+21, x-10:x+11], dtype=float)
    if not np.isfinite(stamp).all():
        return False
    side = np.concatenate((stamp[:, :10], stamp[:, 11:]), axis=1)
    sky = np.median(side)
    noise = max(.01, 1.4826 * np.median(abs(side - sky)))
    if side[10:31].max() - sky >= 4 * noise:
        return False
    column = (stamp[:, 10] - sky) / noise
    if column[20] > 12 and np.count_nonzero(column[10:31] > 6) >= 8:
        return True
    #persistent line visible before calibration
    return (column[20] > (4 if original else 10) and np.all(column > 0)
            and np.count_nonzero(column > (2 if original else 6)) >= 30)


def _scaling_identity(reference_file):
    #recheck compressed detector saturation limits
    return {"compressed_scaling": 1} if reference_file.lower().endswith(".fz") else {}


def tracking_identity(dataset, reference_file, width, height):
    scaling = _scaling_identity(reference_file)
    if (width, height) == (2048, 2028) and reference_file.startswith("science/noirlab-"):
        from .soi_registration import METHOD
        return {**scaling, "soi_tracking": METHOD}
    if (width, height) == (2048, 2056):
        from .inspector import _image_header
        from .ioo_registration import eligible, METHOD
        if eligible(_image_header(dataset / reference_file)):
            return {**scaling, "ioo_tracking": METHOD}
    if (width, height) == (513, 513):
        from .inspector import _image_header
        from .liverpool_metadata import is_rise
        from .rise_registration import METHOD
        if is_rise(_image_header(dataset / reference_file)):
            return {**scaling, "rise_tracking": METHOD}
    return scaling


def candidate_identity(request, wcs_digest, image_digest=None, *, shape=None):
    #candidates come from reference frame alone
    soi = shape == (2028, 2048) and request.reference_file.startswith("science/noirlab-")
    return {**request.model_dump(exclude={"api_key", "spread_frames"}), **_scaling_identity(request.reference_file),
            **({"soi_rows": 1, "soi_columns": 1} if soi else {}),
            "wcs_sha256": wcs_digest,
            "image_sha256": image_digest, "version": 8}


def catalog_warning(result):
    return next((warning for warning in result.get("warnings", [])
                 if "lookup failed" in warning or "lookup is unavailable" in warning), None)


def suggestion_outcome(result):
    #allow another lookup after outages
    warning = catalog_warning(result)
    if warning and not result.get("stars"):
        return {**result, "state": "failed", "message": warning}
    return {**result, "state": "succeeded"}


def reference_candidates(dataset, identity, compute):
    """keep unscreened candidates apart from checks"""
    token = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    path = dataset.parent / f"plate-solve-candidates-{token}.json"
    try:
        saved = json.loads(path.read_text())
        if isinstance(saved, dict) and isinstance(saved.get("stars"), list) and not catalog_warning(saved):
            return saved
    except (OSError, ValueError):
        pass
    result = compute()
    if result["stars"] and not catalog_warning(result):
        PlateSolver._write(path, result)
    return result


def check_recommendations(dataset, reference_file, revision, target, excluded_frames, result, event, progress, spread=False):
    if not result["stars"]:
        return result
    from .comparison_diagnostics import diagnostics, diagnose
    from .comparison_screening import screen_candidates
    from .models import ComparisonDiagnosticsRequest
    check = ComparisonDiagnosticsRequest(reference_file=reference_file, revision=revision,
        target=target, comparisons=[star["pixel"] for star in result["stars"]], excluded_frames=excluded_frames,
        spread_frames=spread)
    diagnostic_path, frames, diagnostic_identity = diagnostics.context(dataset, check)
    saved = diagnostics.status(dataset, check)
    if saved.get("state") == "succeeded":
        measurements = saved
        progress("Using saved comparison-star measurements…", len(frames), len(frames))
    else:
        progress("Checking suggested stars across retained frames…", 0, len(frames))
        measurements = diagnose(dataset, check, frames, event,
            lambda done, total: progress(f"Checking suggested stars: frame {done} of {total}…", done, total))
    if event.is_set():
        raise InterruptedError
    with diagnostics.lock:
        if saved.get("state") != "succeeded" and diagnostic_path not in diagnostics.tasks:
            diagnostics.write(diagnostic_path, {**measurements, "state": "succeeded",
                "request": diagnostic_identity, "source": "suggestions",
                "completed_frames": len(frames), "total_frames": len(frames),
                "message": "Comparison diagnostics complete. Review coverage and relative scatter."})
    stars, rejected, warnings = screen_candidates(result["stars"], measurements)
    if spread and reference_file.lower().endswith("-e91.fits.fz"):
        from .archive_providers import archive_dataset
        from .comparison_screening import mark_masked_comparisons
        if archive_dataset(dataset) == "lco":
            stars = mark_masked_comparisons(stars, result["stars"], measurements)
    return {**result, "stars": stars, "rejected": [*result.get("rejected", []), *rejected],
        "warnings": [*result.get("warnings", []), *warnings],
        "message": f"Suggested {len(stars)} comparison stars after across-frame checks." if stars else
                   "No comparison stars passed the checks. Choose comparison stars manually."}


class ComparisonSuggester:
    def __init__(self):
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="comparison-stars")
        self.lock = Lock()
        self.tasks: dict[Path, Event] = {}

    def _identity(self, dataset, context, request):
        from .frame_exclusions import load_exclusions
        review_path = dataset.parent / "observation-review.json"
        review = json.loads(review_path.read_text()) if review_path.exists() else {"frames": [{"path": name} for name in context["files"]]}
        context["suggestion_excluded_frames"] = load_exclusions(dataset.parent, review, context["revision"])
        solved = plate_solver.status(dataset, context, planet_name=request.planet_name)
        if solved["state"] != "succeeded" or solved.get("calibrated", False) != request.calibrated:
            raise ValueError("Plate solve the displayed raw or calibrated frame before suggesting stars.")
        wcs_path = plate_solver._path(dataset, context).with_suffix(".fits")
        if not wcs_path.is_file():
            raise ValueError("This frame has no saved plate solution. Plate solve it first.")
        width, height = solved.get("width", 0), solved.get("height", 0)
        if not (0 <= request.target[0] < width and 0 <= request.target[1] < height):
            raise ValueError("Select a target inside this frame.")
        context["candidate_identity"] = candidate_identity(request, hashlib.sha256(wcs_path.read_bytes()).hexdigest(),
                                                           solved.get("upload_sha256"), shape=(height, width))
        identity = {**context["candidate_identity"], "excluded_frames": sorted(context["suggestion_excluded_frames"]),
                    **tracking_identity(dataset, request.reference_file, width, height),
                    **({"spread_frames": True} if request.spread_frames else {})}
        token = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        #idle checks already know this prefix
        return dataset.parent / f"plate-solve-suggestions-{token}.json", wcs_path, solved

    def status(self, dataset, context, request):
        path, _, solved = self._identity(dataset, context, request)
        payload = json.loads(path.read_text()) if path.is_file() else {"state": "idle", "message": "", "stars": []}
        if payload.get("state") == "succeeded":
            payload = suggestion_outcome(payload)
        with self.lock:
            if payload["state"] in {"queued", "solving"} and path not in self.tasks:
                payload = {**payload, "state": "failed", "message": "Star suggestions were interrupted. Try again."}
        return {**payload, "reference_file": context["reference_file"], "frame_review_revision": context["revision"],
                "planet_name": request.planet_name, "width": solved["width"], "height": solved["height"],
                "target": list(request.target), "filter_name": request.filter_name, "method": request.method, "calibrated": request.calibrated}

    def start(self, dataset, context, request):
        path, wcs_path, _ = self._identity(dataset, context, request)
        current = self.status(dataset, context, request)
        with self.lock:
            if path in self.tasks or current["state"] == "succeeded":
                return current
            if len(self.tasks) >= 4:
                raise ValueError("Star suggestions are busy. Try again shortly.")
            event = Event()
            self.tasks[path] = event
            payload = {**current, "state": "queued", "message": "Preparing comparison-star suggestions…", "started_at": time.time(),
                       "completed_frames": 0, "total_frames": 0}
            PlateSolver._write(path, payload)
        try:
            self.executor.submit(self._run, path, dataset, context, request, wcs_path, payload, event)
        except RuntimeError:
            with self.lock:
                self.tasks.pop(path, None)
            raise ValueError("The suggestion worker is restarting. Try again shortly.") from None
        return payload

    def _run(self, path, dataset, context, request, wcs_path, payload, event):
        def progress(message, completed=None, total=None):
            with self.lock:
                if event.is_set():
                    raise InterruptedError
                payload.update(state="solving", message=message, progress=[*payload.get("progress", []), message][-20:])
                if completed is not None and total is not None:
                    payload.update(completed_frames=completed, total_frames=total)
                PlateSolver._write(path, payload)
        try:
            def compute():
                file = calibrate_reference(dataset, context)[0] if request.calibrated else dataset / context["reference_file"]
                data, _ = read_identification_image(file, calibrated=request.calibrated)
                raw, header = read_image(dataset / context["reference_file"])
                with fits.open(wcs_path) as hdul:
                    wcs = WCS(hdul[0].header).celestial
                return recommend(data, raw, header, wcs, request.target, request.filter_name, request.method, event, progress)
            result = reference_candidates(dataset, context["candidate_identity"], compute)
            result = check_recommendations(dataset, context["reference_file"], context["revision"], request.target,
                                           context["suggestion_excluded_frames"], result, event, progress,
                                           spread=request.spread_frames)
            with self.lock:
                if not event.is_set():
                    PlateSolver._write(path, {**payload, **suggestion_outcome(result)})
        except InterruptedError:
            pass
        except Exception:
            with self.lock:
                if not event.is_set():
                    PlateSolver._write(path, {**payload, "state": "failed", "message": "Could not suggest comparison stars. Try again or select stars manually."})
        finally:
            with self.lock:
                self.tasks.pop(path, None)

    def cancel_all(self, dataset):
        with self.lock:
            for path, event in self.tasks.items():
                if path.parent == dataset.parent:
                    event.set()


comparison_suggester = ComparisonSuggester()
