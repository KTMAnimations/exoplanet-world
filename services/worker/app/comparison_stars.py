"""Comparison-star suggestions adapted from TransitLab's VSP/Stone pipeline.

See THIRD_PARTY_NOTICES.md. Quality checks rank candidates and provide advice;
EXOTIC receives up to ten distinct in-frame comparison options.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock

import astropy.units as u
import numpy as np
import requests
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS

from .astrometry import PlateSolver, plate_solver
from .calibration import calibrate_reference, read_image
from .color_camera import read_identification_image

GAIA = ("https://gea.esac.esa.int/tap-server/tap/sync", "https://gaia.ari.uni-heidelberg.de/tap/sync")
# A Gaia archive that did not answer is asked last for ten minutes. One that is down otherwise costs every
# comparison-star check its full timeout, about a minute in the browser, before the other archive is asked.
GAIA_FAILURE_PAUSE = 600
_gaia_failures: dict[str, float] = {}


def gaia_endpoints(now: float | None = None) -> list[str]:
    now = time.monotonic() if now is None else now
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
    # Decimal RA is degrees; sexagesimal RA is hours, including space-separated values.
    unit = u.hourangle if isinstance(ra, str) and re.search(r"[:h\s]", ra.strip()) else u.deg
    return SkyCoord(ra, dec, unit=(unit, u.deg))


def band_for_filter(name: str) -> str | None:
    if name.strip() in {"v", "b", "r", "i"}:
        return None  # Case-sensitive non-Johnson/Cousins identifiers.
    return BANDS.get(re.sub(r"[\s_'-]", "", name.lower()))


def download(url: str, *, params=None, data=None, event: Event) -> str:
    if event.is_set():
        raise InterruptedError
    with requests.request("POST" if data else "GET", url, params=params, data=data,
                          timeout=(5, 20), stream=True) as response:
        response.raise_for_status()
        chunks, size = [], 0
        for chunk in response.iter_content(8192):
            if event.is_set():
                raise InterruptedError
            size += len(chunk)
            if size > 5_000_000:
                raise ValueError("Catalog response exceeds the field limit.")
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8")


def query_gaia(center: SkyCoord, radius: float, event: Event) -> list[dict]:
    query = f"""SELECT TOP 2000 source_id,ra,dec,phot_g_mean_mag,bp_rp,ruwe,
        phot_g_mean_flux_over_error,phot_variable_flag,pmra,pmdec,ref_epoch
        FROM gaiadr3.gaia_source WHERE CONTAINS(POINT('ICRS',ra,dec),
        CIRCLE('ICRS',{center.ra.deg:.8f},{center.dec.deg:.8f},{radius:.8f}))=1
        AND phot_g_mean_mag<17 ORDER BY phot_g_mean_mag ASC"""
    for endpoint in gaia_endpoints():
        try:
            result = download(endpoint, data={"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv",
                                             "MAXREC": "2000", "QUERY": query}, event=event)
            rows = list(csv.DictReader(io.StringIO(result)))
            if rows and not {"ra", "dec", "source_id"}.issubset(rows[0]):
                raise ValueError("Invalid catalog response")
            _gaia_failures.pop(endpoint, None)
            return rows
        # A mirror that answers with an error page instead of CSV raises csv.Error; try the next one.
        except (requests.RequestException, ValueError, csv.Error):
            _gaia_failures[endpoint] = time.monotonic()
            continue
    raise ValueError("Gaia catalog lookup is unavailable.")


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
    entries = payload.get("VSXObjects", {}).get("VSXObject", [])
    if isinstance(entries, dict):
        entries = [entries]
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
    # NASA's documented MicroObservatory main-camera linearity limit is 4095
    # ADU, even though its 12-bit samples are stored in BITPIX=16 FITS files.
    # https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/how-to-submit-your-data/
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


def append_gaia_candidates(catalog, candidates, target_mag, event):
    """Preserve ordered 5-arcsecond deduplication with vector sky comparisons."""
    if event.is_set():
        raise InterruptedError
    if not catalog:
        return
    initial_count = len(candidates)
    # Build coordinates once. Rebuilding SkyCoord for the growing candidate
    # list, or calling separation once per pair, is costly in crowded fields.
    positions = SkyCoord([entry["sky"] for entry in [*candidates, *catalog]])
    accepted = list(range(initial_count))
    for index, entry in enumerate(catalog):
        if event.is_set():
            raise InterruptedError
        magnitude = number(entry.get("phot_g_mean_mag"))
        if accepted and np.any(entry["sky"].separation(positions[accepted]).arcsec < 5):
            continue
        candidates.append({**entry, "source": "Gaia", "label": "Gaia " + str(entry["source_id"])[-8:],
                           "magnitude": magnitude, "magnitude_band": "Gaia G"})
        accepted.append(initial_count + index)


def measure_star(data: np.ndarray, x: float, y: float, *, saturation=None, raw=None, min_snr=25) -> dict:
    """Local centroid, empirical sky noise, aperture SNR estimate and moments."""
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
    # An empirical second peak test complements the catalog neighbor check.
    from scipy.ndimage import maximum_filter
    local_peaks = (signal == maximum_filter(signal, size=3)) & (signal > .4 * np.nanmax(signal[radius <= 5])) & (radius <= 7)
    if local_peaks.sum() > 1:
        raise ValueError("multiple nearby peaks; possible blend")
    return {"pixel": [round(ix + dx), round(iy + dy)], "fwhm": round(fwhm, 2),
            "snr": round(snr, 1), "flux": flux, "peak": peak}


def image_candidates(data, wcs, known, event):
    """Back up incomplete catalogs with significant, spatially distinct peaks."""
    from scipy.ndimage import maximum_filter
    finite = np.isfinite(data)
    values = data[finite]
    if not values.size:
        return []
    sky = float(np.median(values))
    noise = max(.01, float(1.4826 * np.median(np.abs(values - sky))))
    pixels = np.where(finite, data, -np.inf)
    peaks = np.argwhere((pixels == maximum_filter(pixels, size=9)) & (pixels > sky + 5 * noise))
    order = sorted(peaks, key=lambda point: pixels[tuple(point)], reverse=True)[:100]
    result = []
    known_sky = SkyCoord([entry["sky"] for entry in known]) if known else None
    for y, x in order:
        if event.is_set():
            raise InterruptedError
        if not (22 <= x < data.shape[1] - 22 and 22 <= y < data.shape[0] - 22):
            continue
        sky_position = wcs.pixel_to_world(int(x), int(y)).icrs
        # Preserve catalog identity and its quality notes at matched positions.
        if known_sky is not None and np.any(sky_position.separation(known_sky).arcsec < 5):
            continue
        result.append({"sky": sky_position, "source": "Image", "label": f"Image star {x}, {y}",
                       "magnitude": None, "magnitude_band": None})
        if len(result) == 30:
            break
    return result


def recommend(data, raw, header, wcs, target, filter_name, method, event, progress) -> dict:
    height, width = data.shape
    center = wcs.pixel_to_world((width - 1) / 2, (height - 1) / 2).icrs
    corners = wcs.pixel_to_world([0, width - 1, 0, width - 1], [0, 0, height - 1, height - 1]).icrs
    radius = float(center.separation(corners).deg.max()) * 1.1
    if not math.isfinite(radius) or not 0 < radius <= 5:
        raise ValueError("This field is too large for comparison-star suggestions. Select stars manually.")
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
    # Correct Gaia coordinates from their reference epoch to the observation date.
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
        try:
            sky = coordinate(ra % 360, dec)
        except ValueError:
            continue
        catalog.append({**row, "ra": ra % 360, "dec": dec, "sky": sky})
    target_match = min(catalog, key=lambda row: target_sky.separation(row["sky"]).arcsec, default=None)
    if target_match and target_sky.separation(target_match["sky"]).arcsec > 5:
        target_match = None
    target_mag = number(target_match.get("phot_g_mean_mag")) if target_match else None
    target_color = number(target_match.get("bp_rp")) if target_match else None
    catalog_sky = SkyCoord([entry["ra"] for entry in catalog], [entry["dec"] for entry in catalog], unit=u.deg) if catalog else None
    variable_sky = SkyCoord(variables) if variables else None
    for entry in candidates:
        if event.is_set():
            raise InterruptedError
        entry["sky"] = coordinate(entry["ra"], entry["dec"])
        separations = entry["sky"].separation(catalog_sky).arcsec if catalog_sky is not None else []
        match = catalog[int(np.argmin(separations))] if len(separations) else None
        if match and min(separations) < 5:
            entry.update({key: match.get(key) for key in ("bp_rp", "ruwe", "phot_g_mean_mag", "phot_variable_flag")})
            entry.update(sky=match["sky"], ra=match["ra"], dec=match["dec"])
    append_gaia_candidates(catalog, candidates, target_mag, event)
    # Catalog stars remain preferred; image detections supply alternatives when
    # few catalog comparisons are available. No pixel measurement is invented.
    candidates.extend(image_candidates(data, wcs, [*candidates, *catalog], event))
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
    for entry in candidates:
        if event.is_set():
            raise InterruptedError
        x, y = wcs.world_to_pixel(entry["sky"])
        if not np.isfinite([x, y]).all():
            rejected.append({"label": entry["label"], "reason": "outside the solved image"})
            continue
        pixel = [int(round(float(x))), int(round(float(y)))]
        if not (0 <= pixel[0] < width and 0 <= pixel[1] < height):
            rejected.append({"label": entry["label"], "reason": "outside the solved image"})
            continue
        if np.linalg.norm(np.subtract(pixel, target)) < 6:
            rejected.append({"label": entry["label"], "reason": "target position"})
            continue
        notes = []
        flag = str(entry.get("phot_variable_flag", "")).upper()
        if flag == "VARIABLE" or variable_sky is not None and np.any(entry["sky"].separation(variable_sky).arcsec < 5):
            notes.append("Known variable star")
        if np.hypot(x - target[0], y - target[1]) < max(12, 3 * target_fwhm):
            notes.append("Close to the target")
        separations = entry["sky"].separation(catalog_sky).arcsec if catalog_sky is not None else np.array([])
        if np.any((separations > .5) & (separations < 15)):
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
            # Catalog coordinates remain useful to EXOTIC when our small,
            # fixed-aperture estimator cannot measure the star. Do not invent
            # photometry or turn isolated noise/hot pixels into image stars.
            if entry["source"] == "Image" and str(exc) in {
                "no detectable star", "too narrow to be a reliable star; possible hot pixel",
                "catalog position does not match a nearby star", "background cannot be measured",
                "too little signal for a comparison recommendation",
            }:
                rejected.append({"label": entry["label"], "reason": str(exc)})
                continue
            psf = {"pixel": pixel, "fwhm": None, "snr": None, "flux": None, "peak": None}
            notes.append(f"Preview measurement unavailable: {exc}")
        if np.linalg.norm(np.subtract(psf["pixel"], target)) < 6:
            rejected.append({"label": entry["label"], "reason": "target position"})
            continue
        color = number(entry.get("bp_rp"))
        color_score = max(0, 1 - abs(color - target_color) / .6) if color is not None and target_color is not None else .5
        snr = psf["snr"]
        brightness = min(psf["flux"], target_flux) / max(psf["flux"], target_flux) if psf["flux"] and target_flux else min(1, (snr or 0) / 200)
        centrality = max(0, 1 - float(center.separation(entry["sky"]).deg) / radius)
        score = .30 * color_score + .30 * brightness + .25 * min(1, (snr or 0) / 200) + .15 * centrality
        if entry["source"] == "AAVSO":
            score += .1
        if snr is not None and snr < 25:
            notes.append("Weak signal in preview measurement")
        # Rank measured, unflagged stars first; retain weaker/catalog-only
        # options to fill the remaining EXOTIC slots instead of culling them.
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


def candidate_identity(request, wcs_digest, image_digest=None):
    # The candidates come from the reference frame alone, however many frames check them.
    return {**request.model_dump(exclude={"api_key", "spread_frames"}), "wcs_sha256": wcs_digest,
            "image_sha256": image_digest, "version": 8}


def reference_candidates(dataset, identity, compute):
    """Keep the unscreened reference candidates separate from the retained-frame checks."""
    token = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    path = dataset.parent / f"plate-solve-candidates-{token}.json"
    try:
        saved = json.loads(path.read_text())
        if isinstance(saved, dict) and isinstance(saved.get("stars"), list):
            return saved
    except (OSError, ValueError):
        pass
    result = compute()
    if result["stars"]:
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
                                                           solved.get("upload_sha256"))
        identity = {**context["candidate_identity"], "excluded_frames": sorted(context["suggestion_excluded_frames"]),
                    **({"spread_frames": True} if request.spread_frames else {})}
        token = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        # Existing deployment idle checks already recognize this prefix/state.
        return dataset.parent / f"plate-solve-suggestions-{token}.json", wcs_path, solved

    def status(self, dataset, context, request):
        path, _, solved = self._identity(dataset, context, request)
        payload = json.loads(path.read_text()) if path.is_file() else {"state": "idle", "message": "", "stars": []}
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
                    PlateSolver._write(path, {**payload, **result, "state": "succeeded"})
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
