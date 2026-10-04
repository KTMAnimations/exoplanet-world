from __future__ import annotations

import json
import math
import os
import re
import stat
import zipfile
from pathlib import Path, PurePosixPath
from threading import Event

import numpy as np
import astroalign
import sep
from astropy.io import fits

from .models import ObservationMetadata
from .executions import ReductionCancelled, check_cancelled


FITS_SUFFIXES = (".fits", ".fit", ".fts", ".fits.gz", ".fit.gz", ".fts.gz")
CALIBRATION_NAMES = {"dark", "darks", "flat", "flats", "bias", "biases"}


def _safe_extract(archive: Path, destination: Path, cancelled: Event | None = None) -> None:
    max_files = int(os.environ.get("EXORELAY_MAX_ARCHIVE_FILES", "600"))
    max_unpacked = int(os.environ.get("EXORELAY_MAX_UNPACKED_BYTES", str(2 * 1024**3)))
    destination.mkdir(parents=True, exist_ok=True)
    declared_total = 0
    extracted_total = 0
    with zipfile.ZipFile(archive) as bundle:
        members = bundle.infolist()
        if not members or len(members) > max_files:
            raise ValueError(f"ZIP must contain between 1 and {max_files} entries.")
        for member in members:
            check_cancelled(cancelled)
            name = PurePosixPath(member.filename)
            if name.is_absolute() or ".." in name.parts:
                raise ValueError("ZIP contains an unsafe path.")
            unix_mode = member.external_attr >> 16
            if stat.S_ISLNK(unix_mode):
                raise ValueError("ZIP symlinks are not accepted.")
            declared_total += member.file_size
            if declared_total > max_unpacked:
                raise ValueError("ZIP expands beyond the configured size limit.")
            output = destination.joinpath(*name.parts)
            if member.is_dir():
                output.mkdir(parents=True, exist_ok=True)
                continue
            output.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(member) as source, output.open("wb") as target:
                while chunk := source.read(1024 * 1024):
                    check_cancelled(cancelled)
                    extracted_total += len(chunk)
                    if extracted_total > max_unpacked:
                        raise ValueError("ZIP expands beyond the configured size limit.")
                    target.write(chunk)


def _science_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for candidate in root.rglob("*"):
        if not candidate.is_file() or not candidate.name.lower().endswith(FITS_SUFFIXES):
            continue
        if any(part.lower() in CALIBRATION_NAMES for part in candidate.parts):
            continue
        files.append(candidate)
    return sorted(files)


def _calibration_directory(root: Path, names: set[str]) -> str | None:
    for candidate in root.rglob("*"):
        if candidate.is_dir() and candidate.name.lower() in names:
            if any(item.is_file() and item.name.lower().endswith(FITS_SUFFIXES) for item in candidate.iterdir()):
                return str(candidate)
    return None


def _planet_name(value: object) -> tuple[str, str]:
    host = re.sub(r"[_\s]+", " ", str(value or "").strip())
    if not host:
        raise ValueError("The FITS header does not identify the target object.")
    if re.search(r"\s[b-z]$", host, re.IGNORECASE):
        return host, host.rsplit(" ", 1)[0]
    return f"{host} b", host


def _angular_distance(left: float, right: float) -> float:
    return abs((left - right + math.pi) % (2 * math.pi) - math.pi)


def _stable_candidates(
    images: list[Path], target: dict[str, float], candidates: list[dict[str, float]], cancelled: Event | None = None
) -> list[dict[str, float]]:
    if len(images) < 3 or len(candidates) < 2:
        return candidates
    indices = np.linspace(0, len(images) - 1, min(15, len(images)), dtype=int)
    first_data = np.asarray(fits.getdata(images[0]), dtype=np.float64)
    coordinates = np.array(
        [[target["x"], target["y"]], *[[item["x"], item["y"]] for item in candidates]],
        dtype=np.float64,
    )
    ratios: list[list[float]] = [[] for _ in candidates]
    for index in indices:
        check_cancelled(cancelled)
        data = np.asarray(fits.getdata(images[int(index)]), dtype=np.float64)
        try:
            mapped = (
                coordinates
                if index == 0
                else astroalign.find_transform(first_data, data)[0](coordinates)
            )
        except Exception:
            continue
        background = sep.Background(data)
        fluxes, _, flags = sep.sum_circle(
            data - background.back(),
            mapped[:, 0],
            mapped[:, 1],
            8.0,
            err=background.globalrms,
        )
        if flags[0] or not np.isfinite(fluxes[0]) or fluxes[0] <= 0:
            continue
        for candidate_index, flux in enumerate(fluxes[1:]):
            if not flags[candidate_index + 1] and np.isfinite(flux) and flux > 0:
                ratios[candidate_index].append(float(fluxes[0] / flux))

    stable: list[dict[str, float]] = []
    for candidate, values in zip(candidates, ratios, strict=True):
        if len(values) < max(3, len(indices) // 2):
            continue
        series = np.asarray(values)
        relative_scatter = float(np.std(series) / abs(np.mean(series)))
        if relative_scatter <= 0.28:
            stable.append(candidate)
    return stable or candidates


def _detect_stars(images: list[Path], cancelled: Event | None = None) -> tuple[list[int], list[list[int]]]:
    check_cancelled(cancelled)
    image = images[0]
    raw = np.asarray(fits.getdata(image), dtype=np.float64)
    data = np.squeeze(raw)
    if data.ndim > 2:
        data = data.reshape((-1, data.shape[-2], data.shape[-1]))[0]
    if data.ndim != 2:
        return [0, 0], [[0, 0]]
    try:
        background = sep.Background(data)
        background_subtracted = data - background.back()
        sources = sep.extract(background_subtracted, 5 * background.globalrms)
    except Exception:
        return _fallback_coordinates(data)
    height, width = data.shape
    center_x, center_y = width / 2, height / 2
    usable: list[dict[str, float]] = []
    for source in sources:
        x, y = float(source["x"]), float(source["y"])
        segmented_flux, peak = float(source["flux"]), float(source["peak"])
        aperture_flux = float(
            sep.sum_circle(background_subtracted, [x], [y], 8.0)[0][0]
        )
        if (
            18 < x < width - 18
            and 18 < y < height - 18
            and segmented_flux > 0
            and aperture_flux > 0
            and peak < 60_000
            # MicroObservatory images are deliberately undersampled: real stars
            # commonly measure about 0.7 px on both SEP axes.  The old 0.8/0.6
            # cut rejected every source in those NASA checkout datasets.
            and float(source["a"]) >= 0.5
            and float(source["b"]) >= 0.45
        ):
            usable.append(
                {
                    "x": x,
                    "y": y,
                    "flux": aperture_flux,
                    "segmented_flux": segmented_flux,
                    "distance": math.hypot(x - center_x, y - center_y),
                }
            )
    if not usable:
        return _fallback_coordinates(data)
    target = min(usable, key=lambda item: item["distance"])

    candidates = [
        item
        for item in usable
        if 35
        <= math.hypot(item["x"] - target["x"], item["y"] - target["y"])
        <= min(width, height) * 0.22
        and target["flux"] * 0.8 <= item["flux"] <= target["flux"] * 1.5
        and item["flux"] / item["segmented_flux"] <= 2.5
    ]
    candidates.sort(
        key=lambda item: (
            abs(math.log(item["flux"] / target["flux"])),
            math.hypot(item["x"] - target["x"], item["y"] - target["y"]),
        )
    )
    if not candidates:
        candidates = [
            item
            for item in usable
            if item is not target
            and math.hypot(item["x"] - target["x"], item["y"] - target["y"]) >= 25
        ]
        candidates.sort(
            key=lambda item: (
                abs(math.log(max(item["flux"], 1e-9) / max(target["flux"], 1e-9))),
                math.hypot(item["x"] - target["x"], item["y"] - target["y"]),
            )
        )
    try:
        stable = _stable_candidates(images, target, candidates, cancelled)
    except ReductionCancelled:
        raise
    except Exception:
        stable = candidates
    diverse: list[dict[str, float]] = []
    for item in stable:
        angle = math.atan2(item["y"] - target["y"], item["x"] - target["x"])
        conflicts = [
            index
            for index, chosen in enumerate(diverse)
            if _angular_distance(angle, chosen["angle"]) < math.radians(25)
        ]
        if not conflicts:
            diverse.append({**item, "angle": angle})
        elif item["distance"] > diverse[conflicts[0]]["distance"]:
            diverse[conflicts[0]] = {**item, "angle": angle}
    def compass_order(item: dict[str, float]) -> tuple[int, float]:
        delta_x = item["x"] - target["x"]
        delta_y = item["y"] - target["y"]
        if delta_y < 0 and abs(delta_y) >= abs(delta_x):
            group = 0
        elif delta_y >= 0 and abs(delta_y) >= abs(delta_x):
            group = 1
        elif delta_x < 0:
            group = 2
        else:
            group = 3
        return group, item["distance"]

    ordered = sorted(diverse, key=compass_order)
    comparisons = [[round(item["x"]), round(item["y"])] for item in ordered[:8]]
    if not comparisons:
        _, comparisons = _fallback_coordinates(
            data,
            target=[round(target["x"]), round(target["y"])],
        )
    return [round(target["x"]), round(target["y"])], comparisons


def _fallback_coordinates(
    data: np.ndarray, target: list[int] | None = None
) -> tuple[list[int], list[list[int]]]:
    """Supply starting positions without deciding whether the science is usable.

    EXOTIC's non-interactive mode requires coordinates. These are only seeds for
    EXOTIC's own centroid fitting and comparison-star evaluation, so a low
    confidence suggestion must never reject an otherwise readable dataset.
    """
    height, width = data.shape
    finite = np.where(np.isfinite(data), data, -np.inf)
    if target is None:
        margin_x = max(1, width // 4)
        margin_y = max(1, height // 4)
        central = finite[margin_y : height - margin_y, margin_x : width - margin_x]
        if central.size and np.isfinite(central).any():
            local_y, local_x = np.unravel_index(np.argmax(central), central.shape)
            target = [int(local_x + margin_x), int(local_y + margin_y)]
        else:
            target = [width // 2, height // 2]

    search = finite.copy()
    edge = max(1, min(18, width // 8, height // 8))
    search[:edge, :] = -np.inf
    search[-edge:, :] = -np.inf
    search[:, :edge] = -np.inf
    search[:, -edge:] = -np.inf
    yy, xx = np.ogrid[:height, :width]
    separation = max(8, min(25, min(width, height) // 8))
    search[(xx - target[0]) ** 2 + (yy - target[1]) ** 2 <= separation**2] = -np.inf

    comparisons: list[list[int]] = []
    for _ in range(8):
        if not np.isfinite(search).any():
            break
        y, x = np.unravel_index(np.argmax(search), search.shape)
        comparisons.append([int(x), int(y)])
        search[(xx - x) ** 2 + (yy - y) ** 2 <= separation**2] = -np.inf

    if not comparisons:
        comparison = [max(0, min(width - 1, width // 4)), max(0, min(height - 1, height // 4))]
        if comparison == target:
            comparison = [max(0, width - 1), max(0, height - 1)]
        comparisons = [comparison]
    return target, comparisons


def _header_value(header: fits.Header, names: tuple[str, ...], default: object = None) -> object:
    for name in names:
        if name in header and header[name] not in (None, ""):
            return header[name]
    return default


def prepare_observation(
    *,
    archive: Path,
    dataset: Path,
    output: Path,
    observer_code: str,
    build_initialization: bool = True,
    cancelled: Event | None = None,
) -> ObservationMetadata:
    check_cancelled(cancelled)
    _safe_extract(archive, dataset, cancelled)
    check_cancelled(cancelled)
    science = _science_files(dataset)
    if not science:
        raise ValueError("The ZIP does not contain any science FITS images.")
    first = science[0]
    header = fits.getheader(first)
    planet, host = _planet_name(_header_value(header, ("OBJECT", "OBJNAME", "TARGET")))

    telescope = str(_header_value(header, ("TELESCOP", "OBSERVAT", "INSTRUME"), "Unknown telescope"))
    observed = str(_header_value(header, ("UT-OBS", "DATE-OBS", "DATE_OBS", "DATE"), ""))[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", observed):
        raise ValueError("The FITS header does not contain a valid observation date.")
    observatory = str(_header_value(header, ("OBSERVAT",), ""))
    instrument = (
        "micro" if "whipple" in observatory.lower() or "microobservatory" in telescope.lower()
        or telescope.lower() in {"cecilia", "donald", "ben", "ed", "annie"}
        else "table" if "table mountain" in observatory.lower() or telescope.lower() == "luke"
        else None
    )
    latitude = float(_header_value(header, ("LATITUDE", "SITELAT", "LAT"), 31.68 if instrument == "micro" else 34.38 if instrument == "table" else 0))
    longitude = float(_header_value(header, ("LONGITUD", "LONGITUDE", "SITELONG", "LONG"), -110.88 if instrument == "micro" else -117.68 if instrument == "table" else 0))
    if str(_header_value(header, ("COUNTRY",), "")).upper() == "USA" and longitude > 0:
        longitude = -longitude
    elevation = float(_header_value(header, ("HEIGHT", "ELEVATION", "SITEELEV", "ALT-OBS"), 2292 if instrument == "table" else 1268 if instrument == "micro" else 0))
    image_scale = float(_header_value(header, ("IM_SCALE", "PIXSCALE", "SECPIX"), 0)) or None
    exposure = float(_header_value(header, ("EXPTIME", "EXPOSURE"), 0)) or None
    raw_filter = str(_header_value(header, ("FILTER", "FILT"), "CV"))
    filter_name = "CV" if raw_filter.lower() in {"clear", "none", "open"} else raw_filter
    secondary = "MOBS" if instrument == "micro" else ""

    # Persist the actual archive metadata for AAVSO setup before EXOTIC runs.
    # Hardware specifications are resolved only for recognized NASA instruments.
    setup = {
        "telescope": telescope,
        "observatory": observatory,
        "instrument": instrument,
        "latitude": latitude,
        "longitude": longitude,
        "elevation": elevation,
        "filter": filter_name,
        "width": int(header.get("NAXIS1", 0)),
        "height": int(header.get("NAXIS2", 0)),
    }
    (output.parent / "observing-setup.json").write_text(
        json.dumps(setup, indent=2), encoding="utf-8"
    )

    initialization_path = output.parent / "inits.json"
    if build_initialization:
        # EXOTIC requires pixel-coordinate seeds in headless mode. They are
        # deliberately best-effort: EXOTIC owns centroid fitting and scientific
        # evaluation, while this wrapper only prevents an interactive prompt.
        target, comparisons = _detect_stars(science, cancelled)
        check_cancelled(cancelled)
        output.mkdir(parents=True, exist_ok=True)
        initialization = {
            "user_info": {
                "Directory with FITS files": str(dataset),
                "Directory to Save Plots": str(output),
                "Directory of Flats": _calibration_directory(dataset, {"flat", "flats"}),
                "Directory of Darks": _calibration_directory(dataset, {"dark", "darks"}),
                "Directory of Biases": _calibration_directory(dataset, {"bias", "biases"}),
                "AAVSO Observer Code (blank if none)": observer_code or "N/A",
                "Secondary Observer Codes (blank if none)": secondary or "N/A",
                "Observation date": observed,
                "Obs. Latitude": f"{latitude:+.6f}",
                "Obs. Longitude": f"{longitude:+.6f}",
                "Obs. Elevation (meters)": elevation,
                "Camera Type (CCD or DSLR)": "CCD",
                "Pixel Binning": "1x1",
                "Filter Name (aavso.org/filters)": filter_name,
                "Observing Notes": "Archival observation reduced with Exoplanet World and EXOTIC.",
                "Plate Solution? (y/n)": "n",
                "Add Comparison Stars from AAVSO? (y/n)": "n",
                "Target Star X & Y Pixel": target,
                "Comparison Star(s) X & Y Pixel": comparisons,
                "Demosaic Format": None,
                "Demosaic Output": None,
            },
            "planetary_parameters": {
                "Planet Name": planet,
                "Host Star Name": host,
            },
            "optional_info": {
                "Pre-reduced File:": None,
                "Pre-reduced File Time Format (BJD_TDB, JD_UTC, MJD_UTC)": None,
                "Pre-reduced File Units of Flux (flux, magnitude, millimagnitude)": None,
                "Comparison Star used in Photometry (leave blank if none)": None,
                "Filter Minimum Wavelength (nm)": 350.0 if filter_name == "CV" else None,
                "Filter Maximum Wavelength (nm)": 1000.0 if filter_name == "CV" else None,
                "Image Scale (Ex: 5.21 arcsecs/pixel)": image_scale,
                "Exposure Time (s)": exposure,
            },
        }
        initialization_path.write_text(json.dumps(initialization, indent=2), encoding="utf-8")
    return ObservationMetadata(
        target=planet,
        telescope=telescope,
        observed_at=observed,
        frame_count=len(science),
        initialization_path=str(initialization_path) if build_initialization else "",
    )
