from __future__ import annotations

import json
import os
import re
import stat
import shutil
import zipfile
from pathlib import Path, PurePosixPath
from threading import Event

import numpy as np
from astropy.io import fits
from astropy.time import Time
from dateutil.parser import parse as parse_date

from .models import ObservationMetadata, ReductionSelection
from .executions import check_cancelled
from .frame_checks import frame_warning


FITS_SUFFIXES = (".fits", ".fit", ".fts", ".fits.gz", ".fit.gz", ".fts.gz")
CALIBRATION_FOLDERS = {"darks": {"dark", "darks", "cal"}, "flats": {"flat", "flats"}, "biases": {"bias", "biases"}}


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


def _frame_kind(candidate: Path, root: Path) -> str:
    master = re.fullmatch(r"master[-_ ]?(bias|dark|flat)\.(?:fits|fit|fts)(?:\.gz)?", candidate.name, re.I)
    if master:
        return {"bias": "biases", "dark": "darks", "flat": "flats"}[master.group(1).lower()]
    for kind, names in CALIBRATION_FOLDERS.items():
        if any(part.lower() in names for part in candidate.relative_to(root).parts[:-1]):
            return kind
    try:
        header = fits.getheader(candidate)
        image_type = str(_header_value(header, ("IMAGETYP", "FRAME", "OBSTYPE"), "")).lower()
        for kind, marker in (("darks", "dark"), ("flats", "flat"), ("biases", "bias")):
            if marker in image_type:
                return kind
    except (OSError, ValueError):
        pass
    return "science"


def _science_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for candidate in root.rglob("*"):
        if not candidate.is_file() or not candidate.name.lower().endswith(FITS_SUFFIXES):
            continue
        if _frame_kind(candidate, root) != "science":
            continue
        files.append(candidate)
    return sorted(files)


def _calibration_files(root: Path, cancelled: Event | None = None) -> dict[str, list[Path]]:
    files = {kind: [] for kind in CALIBRATION_FOLDERS}
    for candidate in sorted(root.rglob("*")):
        check_cancelled(cancelled)
        if candidate.is_file() and candidate.name.lower().endswith(FITS_SUFFIXES):
            kind = _frame_kind(candidate, root)
            if kind in files:
                files[kind].append(candidate)
    return files


def _planet_name(value: object) -> tuple[str, str]:
    host = re.sub(r"[_\s]+", " ", str(value or "").strip())
    if not host:
        raise ValueError("The FITS header does not identify the target object.")
    if re.search(r"\s[b-z]$", host, re.IGNORECASE):
        return host, host.rsplit(" ", 1)[0]
    return f"{host} b", host


def _header_value(header: fits.Header, names: tuple[str, ...], default: object = None) -> object:
    for name in names:
        if name in header and header[name] not in (None, ""):
            return header[name]
    return default


def _image_header(path: Path) -> fits.Header:
    with fits.open(path, memmap=False) as hdus:
        for hdu in hdus:
            if hdu.header.get("NAXIS") == 2:
                if hdu.header.get("BAYERPAT"):
                    raise ValueError("Bayer color images require a separate demosaicing workflow.")
                return hdu.header.copy()
    raise ValueError("Only two-dimensional FITS images are supported. Color data requires a separate demosaicing workflow.")


def calibration_mismatch(header: fits.Header, science: fits.Header, kind: str) -> str | None:
    """Known header conflicts shared by the preview and EXOTIC input checks.

    Missing optional metadata does not establish a conflict. Temperature-based
    preview selection and CCDProc processing are deliberately separate.
    """
    if (header.get("NAXIS1"), header.get("NAXIS2")) != (science.get("NAXIS1"), science.get("NAXIS2")):
        return "different image dimensions"
    for keys in [("TELESCOP",), ("INSTRUME",), ("XBINNING", "CCDXBIN"), ("YBINNING", "CCDYBIN"), ("GAIN",), ("CCDGAIN",)]:
        left, right = _header_value(header, keys), _header_value(science, keys)
        if (left is not None and right is not None and left != right
                and str(left).strip().lower() != str(right).strip().lower()):
            return f"different {keys[0]}"
    if kind == "flat":
        left, right = _header_value(header, ("FILTER", "FILT")), _header_value(science, ("FILTER", "FILT"))
        if left is not None and right is not None and str(left).strip().lower() != str(right).strip().lower():
            return "different filter"
    return None


def validate_calibration_inputs(
    dataset: Path, retained_frames: list[dict], cancelled: Event | None = None,
) -> dict[str, list[Path]]:
    """Reject conflicting supplied calibrations without silently dropping them."""
    if not dataset.is_dir():
        raise ValueError("The extracted observation is unavailable. Inspect the upload again.")
    files = _calibration_files(dataset, cancelled)
    if not any(files.values()):
        return files
    science_headers = []
    for frame in retained_frames:
        check_cancelled(cancelled)
        try:
            science_headers.append((frame["path"], _image_header(dataset / frame["path"])))
        except (OSError, ValueError) as exc:
            raise ValueError(f"Cannot read retained science frame {frame['path']}.") from exc
    conflicts = []
    for kind, candidates in files.items():
        for candidate in candidates:
            check_cancelled(cancelled)
            name = candidate.relative_to(dataset).as_posix()
            try:
                header = _image_header(candidate)
            except (OSError, ValueError):
                conflicts.append(f"{name}: unreadable or unsupported FITS calibration")
                continue
            for science_name, science_header in science_headers:
                reason = calibration_mismatch(header, science_header, {"darks": "dark", "flats": "flat", "biases": "bias"}[kind])
                if reason:
                    conflicts.append(f"{name}: {reason} compared with {science_name}")
                    break
    if conflicts:
        details = "; ".join(conflicts[:10])
        if len(conflicts) > 10:
            details += f"; and {len(conflicts) - 10} more"
        raise ValueError(
            f"EXOTIC was not started because {len(conflicts)} supplied calibration file(s) are incompatible: {details}. "
            "Correct the calibration files in the ZIP and upload it again. No calibration files were silently omitted."
        )
    return files


def _frame_time(header: fits.Header) -> float:
    # Match EXOTIC's header preference and midpoint convention, for ordering only.
    key = next((key for key in ("UT-OBS", "JULIAN", "MJD-OBS", "DATE-OBS") if key in header), None)
    if key is None:
        raise ValueError("A science frame is missing an observation timestamp.")
    if key in {"UT-OBS", "DATE-OBS"}:
        value = str(header[key])
        if key == "DATE-OBS" and "T" not in value:
            value = f"{value}T{header['TIME-OBS']}"
        jd = float(Time(parse_date(value)).jd)
    else:
        jd = float(header[key]) + (2400000.5 if key == "MJD-OBS" else 0)
    exposure = float(_header_value(header, ("EXPTIME", "EXPOSURE", "EXP"), 0))
    if "start" in header.comments[key]:
        jd += exposure / 172800
    if not np.isfinite(jd):
        raise ValueError("A science frame has an invalid observation timestamp.")
    return jd


def _number(header: fits.Header, names: tuple[str, ...], default=None):
    value = _header_value(header, names, default)
    return float(value) if value is not None else None


def prepare_observation(
    *, archive: Path, dataset: Path, output: Path, observer_code: str,
    build_initialization: bool = True, selection: ReductionSelection | None = None,
    cancelled: Event | None = None,
) -> ObservationMetadata:
    check_cancelled(cancelled)
    _safe_extract(archive, dataset, cancelled)
    science = _science_files(dataset)
    calibration_files = _calibration_files(dataset, cancelled)
    if not science:
        raise ValueError("The ZIP does not contain any science FITS images.")
    frames = []
    headers = {}
    for image in science:
        check_cancelled(cancelled)
        relative = image.relative_to(dataset).as_posix()
        try:
            header = _image_header(image)
            jd = _frame_time(header)
            headers[relative] = header
            frames.append({"path": relative, "name": image.name, "width": header["NAXIS1"],
                           "height": header["NAXIS2"], "observed_at": Time(jd, format="jd").isot,
                           "jd": jd, "error": None, "warning": frame_warning(image)})
        except (OSError, ValueError, KeyError) as exc:
            frames.append({"path": relative, "name": image.name, "width": 0, "height": 0,
                           "observed_at": None, "jd": None, "error": str(exc), "warning": None})
    frames.sort(key=lambda frame: (frame["jd"] is None, frame["jd"] or 0, frame["path"]))
    readable = next((frame for frame in frames if frame["error"] is None), None)
    if readable is None:
        raise ValueError("The ZIP has no readable, timestamped two-dimensional science images.")
    header = headers[readable["path"]]
    object_name = _header_value(header, ("OBJECT", "OBJNAME", "TARGET"), "")
    planet, _ = _planet_name(object_name) if object_name else ("", "")
    telescope = str(_header_value(header, ("TELESCOP", "OBSERVAT", "INSTRUME"), "Unknown telescope"))
    observatory = str(_header_value(header, ("OBSERVAT",), ""))
    creator = str(header.get("CREATOR", ""))
    micro = ("microobservatory" in f"{telescope} {creator}".lower() or "whipple" in observatory.lower()
             or telescope.lower() in {"cecilia", "donald", "ben", "ed", "annie"})
    table = "table mountain" in observatory.lower() or telescope.lower() == "luke"
    instrument = "micro" if micro else "table" if table else None
    latitude = _number(header, ("LATITUDE", "SITELAT", "LAT"), 31.675467 if micro else 34.38 if table else None)
    longitude = _number(header, ("LONGITUD", "LONGITUDE", "SITELONG", "LONG"), -110.951376 if micro else -117.68 if table else None)
    if longitude is not None and str(header.get("COUNTRY", "")).upper() == "USA" and longitude > 0:
        longitude = -longitude
    elevation = _number(header, ("HEIGHT", "ELEVATION", "SITEELEV", "ALT-OBS"), 1268 if micro else 2292 if table else None)
    bx = _header_value(header, ("XBINNING", "CCDXBIN"))
    by = _header_value(header, ("YBINNING", "CCDYBIN"))
    binning = f"{int(bx)}x{int(by)}" if bx and by else str(header.get("CCDSUM", "")).replace(" ", "x") or ("2x2" if micro else "")
    raw_filter = str(_header_value(header, ("FILTER", "FILT"), ""))
    filter_name = "MObs CV" if micro and raw_filter.lower() in {"", "cv", "clear", "none", "open"} else raw_filter
    observed = readable["observed_at"][:10]
    setup = {"telescope": telescope, "observatory": observatory, "instrument": instrument,
             "latitude": latitude, "longitude": longitude, "elevation": elevation,
             "filter": filter_name, "width": readable["width"], "height": readable["height"]}
    settings = {"planet_name": planet, "pixel_binning": binning, "filter_name": filter_name,
                "latitude": latitude, "longitude": longitude, "elevation": elevation,
                "filter_min_nm": None, "filter_max_nm": None}
    (output.parent / "observing-setup.json").write_text(json.dumps(setup, indent=2), encoding="utf-8")
    (output.parent / "observation-review.json").write_text(
        json.dumps({"frames": frames, "settings": settings, "telescope": telescope,
                    "calibrations": {kind: bool(files) for kind, files in calibration_files.items()}}, indent=2), encoding="utf-8")
    initialization_path = output.parent / "inits.json"
    if build_initialization:
        if selection is None:
            raise ValueError("Select the target and comparison stars before starting EXOTIC.")
        included = validate_selection(selection, frames)
        calibration_files = validate_calibration_inputs(dataset, included, cancelled)
        reference = headers[included[0]["path"]]
        planet = selection.planet_name.strip()
        if not re.search(r" [b-z]$", planet):
            raise ValueError("Confirm the full planet name, including its lower-case suffix (for example HAT-P-32 b).")
        # EXOTIC reads only direct children and returns the first matching suffix.
        # Stage every retained frame under a uniform name, preserving its exact bytes.
        staged = output.parent / "science-input"
        if staged.exists():
            shutil.rmtree(staged)
        staged.mkdir()
        staged_frames = []
        for index, frame in enumerate(included):
            check_cancelled(cancelled)
            name = f"{index:06d}.fits"
            shutil.copyfile(dataset / frame["path"], staged / name)
            staged_frames.append({"source": frame["path"], "input": name})
        calibration_root = output.parent / "calibration-input"
        if calibration_root.exists():
            shutil.rmtree(calibration_root)
        calibration_directories = {}
        for kind, files in calibration_files.items():
            directory = calibration_root / kind
            if files:
                directory.mkdir(parents=True)
                for index, source in enumerate(sorted(files)):
                    check_cancelled(cancelled)
                    shutil.copyfile(source, directory / f"{index:06d}.fits")
            calibration_directories[kind] = str(directory) if files else None
        output.mkdir(parents=True, exist_ok=True)
        initialization = {
            "user_info": {
                "Directory with FITS files": str(staged), "Directory to Save Plots": str(output),
                "Directory of Flats": calibration_directories["flats"],
                "Directory of Darks": calibration_directories["darks"],
                "Directory of Biases": calibration_directories["biases"],
                "AAVSO Observer Code (blank if none)": observer_code,
                "Secondary Observer Codes (blank if none)": "MOBS" if micro else "",
                "Observation date": included[0]["observed_at"][:10],
                "Obs. Latitude": f"{selection.latitude:+.6f}",
                "Obs. Longitude": f"{selection.longitude:+.6f}",
                "Obs. Elevation (meters)": selection.elevation,
                "Camera Type (CCD or DSLR)": "CCD", "Pixel Binning": selection.pixel_binning,
                "Filter Name (aavso.org/filters)": selection.filter_name.strip(),
                "Observing Notes": f"User-selected stars; {len(selection.excluded_frames)} frames excluded before EXOTIC. Reduced with Exoplanet World.",
                "Plate Solution? (y/n)": "n", "Add Comparison Stars from AAVSO? (y/n)": "n",
                "Target Star X & Y Pixel": list(selection.target),
                "Comparison Star(s) X & Y Pixel": [list(pair) for pair in selection.comparisons],
                "Demosaic Format": None, "Demosaic Output": None,
            },
            "planetary_parameters": {"Planet Name": planet, "Host Star Name": planet.rsplit(" ", 1)[0]},
            "optional_info": {
                "Pre-reduced File:": None, "Pre-reduced File Time Format (BJD_TDB, JD_UTC, MJD_UTC)": None,
                "Pre-reduced File Units of Flux (flux, magnitude, millimagnitude)": None,
                "Comparison Star used in Photometry (leave blank if none)": None,
                "Filter Minimum Wavelength (nm)": selection.filter_min_nm,
                "Filter Maximum Wavelength (nm)": selection.filter_max_nm,
                "Pixel Scale (Ex: 5.21 arcsecs/pixel)": _number(reference, ("IM_SCALE", "PIXSCALE", "SECPIX")),
                "Exposure Time (s)": _number(reference, ("EXPTIME", "EXPOSURE", "EXP")),
            },
        }
        initialization_path.write_text(json.dumps(initialization, indent=2), encoding="utf-8")
        (output.parent / "reduction-selection.json").write_text(
            json.dumps({**selection.model_dump(mode="json"), "staged_frames": staged_frames}, indent=2), encoding="utf-8")
        setup.update(latitude=selection.latitude, longitude=selection.longitude, elevation=selection.elevation,
                     filter=selection.filter_name.strip(), width=included[0]["width"], height=included[0]["height"])
        (output.parent / "observing-setup.json").write_text(json.dumps(setup, indent=2), encoding="utf-8")
        observed = included[0]["observed_at"][:10]
    return ObservationMetadata(target=planet, telescope=telescope, observed_at=observed,
                               frame_count=len(included) if build_initialization else len(science),
                               initialization_path=str(initialization_path) if build_initialization else "")


def validate_selection(selection: ReductionSelection, frames: list[dict]) -> list[dict]:
    known = {frame["path"] for frame in frames}
    if set(selection.excluded_frames) - known or selection.reference_frame not in known:
        raise ValueError("The selected frames do not belong to this observation.")
    included = [frame for frame in frames if frame["path"] not in set(selection.excluded_frames)]
    if not included:
        raise ValueError("Keep at least one science frame.")
    if any(frame["error"] for frame in included):
        raise ValueError("Exclude unreadable frames or frames without valid timestamps before running EXOTIC.")
    if selection.reference_frame != included[0]["path"]:
        raise ValueError("Select stars on the first retained frame in time order. Changing that frame requires selecting the stars again.")
    width, height = included[0]["width"], included[0]["height"]
    if any(frame["width"] != width or frame["height"] != height for frame in included):
        raise ValueError("Retained science frames must have matching image dimensions.")
    if any(x >= width or y >= height for x, y in [selection.target, *selection.comparisons]):
        raise ValueError("Star coordinates must be inside the reference image.")
    return included


def frame_preview(dataset: Path, frame: dict, destination: Path) -> None:
    # Display stretch and vertical orientation affect only the PNG, never the FITS input.
    from matplotlib import image as mpl_image
    data = np.asarray(fits.getdata(dataset / frame["path"]), dtype=float)
    if data.ndim != 2:
        raise ValueError("Only two-dimensional science images can be previewed.")
    finite = data[np.isfinite(data)]
    if not finite.size:
        raise ValueError("This frame has no finite pixel values.")
    lower, upper = np.percentile(finite, (1, 99.5))
    stretched = np.arcsinh(np.clip((data - lower) / max(upper - lower, 1), 0, None) * 10)
    destination.parent.mkdir(exist_ok=True)
    mpl_image.imsave(destination, stretched, cmap="gray", origin="lower")
