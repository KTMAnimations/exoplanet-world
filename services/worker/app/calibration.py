"""CCDProc calibration of a COPY for star identification, never EXOTIC input.

Average master bias; bias-subtracted dark current scaled by exposure; calibrated,
mean-normalized flat. No smoothing, clipping, resampling or cosmic-ray removal.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import astropy.units as u
from importlib.metadata import PackageNotFoundError, version
import numpy as np
from astropy.io import fits
from astropy.nddata import CCDData

from .reference_context import reference_context
from .inspector import FITS_SUFFIXES, _header_value, _frame_kind, _image_header, calibration_mismatch


def read_image(path: Path) -> tuple[np.ndarray, fits.Header]:
    with fits.open(path) as hdul:
        hdu = next((item for item in hdul if item.data is not None), None)
        if hdu is None or hdu.data.ndim != 2 or hdu.data.size > 16_000_000:
            raise ValueError("Preview requires a two-dimensional FITS image of at most 16 million pixels.")
        return np.array(hdu.data, dtype=np.float64), hdu.header.copy()


def _kind(file: Path, dataset: Path) -> tuple[str | None, bool]:
    name = file.name.lower()
    master = re.fullmatch(r"master[-_ ]?(bias|dark|flat)\.(?:fits|fit|fts)(?:\.gz|\.fz)?", name)
    if master:
        return master.group(1), True
    for kind, folders in {"bias": {"bias", "biases"}, "dark": {"dark", "darks"}, "flat": {"flat", "flats"}}.items():
        if folders.intersection(part.lower() for part in file.relative_to(dataset).parts[:-1]):
            return kind, False
    classified = _frame_kind(file, dataset)
    return {"biases": ("bias", False), "darks": ("dark", False), "flats": ("flat", False)}.get(classified, (None, False))


def _exposure(header: fits.Header) -> float | None:
    try:
        value = float(_header_value(header, ("EXPTIME", "EXPOSURE")))
        return value if np.isfinite(value) and value > 0 else None
    except (ValueError, TypeError):
        return None


def _temperature_delta(header: fits.Header, science: fits.Header) -> float | None:
    # CAMTEMP is Kelvin in MicroObservatory files, CCD-TEMP usually Celsius.
    # Compare only the SAME keyword; never mix unit conventions.
    for key in ("CCD-TEMP", "CAMTEMP"):
        try:
            if key in header and key in science and float(header[key]) != -1 and float(science[key]) != -1:
                delta = abs(float(header[key]) - float(science[key]))
                if np.isfinite(delta):
                    return delta
        except (ValueError, TypeError):
            pass
    return None


def calibration_inventory(dataset: Path, reference: dict | None = None) -> dict:
    review = reference or reference_context(dataset)
    header = _image_header(dataset / review["reference_file"])
    groups: dict[str, list[dict]] = {"bias": [], "dark": [], "flat": []}
    skipped, warnings = [], []
    for file in sorted(dataset.rglob("*")):
        if not file.is_file() or not file.name.lower().endswith((*FITS_SUFFIXES, ".fits.fz")):
            continue
        kind, master = _kind(file, dataset)
        if not kind:
            continue
        try:
            candidate = _image_header(file)
            reason = calibration_mismatch(candidate, header, kind)
            if reason:
                skipped.append({"file": file.relative_to(dataset).as_posix(), "reason": reason})
                continue
            groups[kind].append({"file": file.relative_to(dataset).as_posix(), "master": master,
                                 "exposure": _exposure(candidate),
                                 "temperature_delta": _temperature_delta(candidate, header) if kind == "dark" else None})
        except (OSError, ValueError):
            skipped.append({"file": file.relative_to(dataset).as_posix(), "reason": "unreadable FITS calibration"})
    # Prefer original raw calibrations to any existing generated masters.
    for kind, entries in groups.items():
        raw = [entry for entry in entries if not entry["master"]]
        groups[kind] = raw or entries[:1]
        if not groups[kind]:
            warnings.append(f"No compatible {kind} frames in this ZIP.")
    known = [entry["temperature_delta"] for entry in groups["dark"] if entry["temperature_delta"] is not None]
    approximate = False
    if known:
        nearest = min(known)
        # Prefer the closest available dark-temperature group, but a temperature
        # mismatch is an advisory PREVIEW warning, not a new EXOTIC blocker.
        selected = []
        for entry in groups["dark"]:
            if entry["temperature_delta"] is None or entry["temperature_delta"] > nearest + 0.5:
                skipped.append({"file": entry["file"], "reason": "a closer-temperature dark is available"})
            else:
                selected.append(entry)
        groups["dark"] = selected
        if nearest > 2:
            approximate = True
            warnings.append(f"Closest dark temperature differs by {nearest:g} degrees. Dark correction is approximate and for preview only.")
    if skipped:
        warnings.append(f"Skipped {len(skipped)} incompatible or unreadable calibration files.")
    try:
        engine = f"CCDProc {version('ccdproc')}"
        installed = True
    except PackageNotFoundError:
        engine, installed = "CCDProc unavailable", False
        warnings.append("CCDProc is not installed in this worker. Manual selection and EXOTIC remain available.")
    return {"reference_file": review["reference_file"], "frame_review_revision": review["revision"],
            "frames": groups, "counts": {kind: len(entries) for kind, entries in groups.items()},
            "available": installed and any(groups.values()), "warnings": warnings, "skipped": skipped,
            "engine": engine, "combine": "average", "display_only": True, "policy_version": 2,
            "approximate": approximate}


def _ccd(data: np.ndarray) -> CCDData:
    return CCDData(data, unit=u.adu, mask=~np.isfinite(data))


def _average(images: list[CCDData]) -> CCDData:
    import ccdproc
    return ccdproc.combine(images, method="average", mem_limit=128 * 1024**2)


def calibrate_reference(dataset: Path, reference: dict | None = None) -> tuple[Path, dict]:
    inventory = calibration_inventory(dataset, reference)
    if not inventory["available"]:
        if inventory["engine"] == "CCDProc unavailable":
            raise ValueError("Preview calibration is unavailable on this worker. Use the raw image; EXOTIC remains available.")
        raise ValueError("This ZIP has no compatible bias, dark or flat frames. The raw preview is still usable.")
    import ccdproc
    source = dataset / inventory["reference_file"]
    signature = hashlib.sha256(json.dumps(inventory, sort_keys=True).encode())
    all_files = [source] + [dataset / frame["file"] for group in inventory["frames"].values() for frame in group]
    for file in all_files:
        with file.open("rb") as handle:
            signature.update(hashlib.file_digest(handle, "sha256").digest())
    cache = dataset.parent / "preview-calibration" / signature.hexdigest()
    image, report = cache / "reference.fits", cache / "report.json"
    if image.exists() and report.exists():
        return image, json.loads(report.read_text())
    data, header = read_image(source)
    if any(str(header.get(key, "")).strip().lower() in {"true", "t", "yes", "1"} for key in ("BIASSUB", "DARKSUB", "FLATCOR")):
        raise ValueError("This FITS header already records calibration. Use its existing preview; calibration was not applied twice.")
    for group in inventory["frames"].values():
        if len(group) * data.size > 32_000_000:
            raise ValueError("Calibration stack is too large for the preview worker. Manual selection and EXOTIC remain available.")
    science = _ccd(data)
    frames = inventory["frames"]
    warnings = list(inventory["warnings"])
    steps, masters = [], {}
    bias = _average([_ccd(read_image(dataset / entry["file"])[0]) for entry in frames["bias"]]) if frames["bias"] else None
    if bias is not None:
        science = ccdproc.subtract_bias(science, bias)
        steps.append("bias")
        masters["bias"] = bias

    darks = []
    for entry in frames["dark"]:
        pixels, dark_header = read_image(dataset / entry["file"])
        if entry["master"]:
            # A supplied master may already be bias-subtracted; do not guess.
            warnings.append("Supplied master dark skipped: use raw darks so bias subtraction can be verified.")
            continue
        exposure = entry["exposure"]
        if exposure is None:
            warnings.append("Dark without a valid exposure time skipped.")
            continue
        dark = _ccd(pixels)
        if bias is not None:
            dark = ccdproc.subtract_bias(dark, bias).divide(exposure)
        darks.append((dark, exposure, dark_header))
    dark_rate = _average([dark for dark, _, _ in darks]) if bias is not None and darks else None
    if any(not any(key in candidate and key in header for key in ("CCD-TEMP", "CAMTEMP")) for _, _, candidate in darks):
        warnings.append("Detector temperature is missing for some darks; temperature matching cannot be verified.")
    if dark_rate is not None:
        masters["dark-1s"] = dark_rate

    def subtract_dark(ccd: CCDData, exposure: float | None, destination: str) -> tuple[CCDData, bool]:
        if not darks or exposure is None:
            if darks:
                warnings.append(f"{destination}: dark subtraction skipped because exposure time is missing.")
            return ccd, False
        if dark_rate is not None:
            return ccdproc.subtract_dark(ccd, dark_rate, dark_exposure=1 * u.s,
                                        data_exposure=exposure * u.s, scale=True), True
        # With no master bias, a same-exposure raw dark removes bias AND dark.
        matching = [dark for dark, seconds, _ in darks if np.isclose(seconds, exposure, rtol=0, atol=0.001)]
        if not matching:
            warnings.append(f"{destination}: no same-exposure dark; scaling requires a master bias.")
            return ccd, False
        master = _average(matching)
        if destination == "Reference":
            masters["dark"] = master
        return ccdproc.subtract_dark(ccd, master, dark_exposure=exposure * u.s,
                                    data_exposure=exposure * u.s, scale=False), True

    science, dark_applied = subtract_dark(science, _exposure(header), "Reference")
    if dark_applied:
        steps.append("dark")
    flats = []
    for entry in frames["flat"]:
        flat = _ccd(read_image(dataset / entry["file"])[0])
        if not entry["master"]:
            if bias is not None:
                flat = ccdproc.subtract_bias(flat, bias)
            flat, _ = subtract_dark(flat, entry["exposure"], "Flat")
        flats.append(flat)
    if flats:
        master = _average(flats)
        valid = np.isfinite(master.data) & (master.data > 0) & ~np.asarray(master.mask, dtype=bool)
        if not valid.any():
            raise ValueError("The corrected flat has no valid positive pixels. Continue with the raw image.")
        # Never clamp bad flat pixels or interpolate stars: mask them instead.
        master.mask = ~valid
        master.data[~valid] = np.nan
        normalization = float(np.mean(master.data[valid]))
        science = ccdproc.flat_correct(science, master, norm_value=normalization)
        masters["flat-normalized"] = master.divide(normalization)
        steps.append("flat")
        inventory["flat_normalization"] = normalization
    if not steps:
        raise ValueError("No calibration could be safely applied with these files and exposure times. Use the raw image.")
    calibrated = np.array(science.data, dtype=np.float64)
    if science.mask is not None:
        calibrated[science.mask] = np.nan
    if not np.isfinite(calibrated).any():
        raise ValueError("Calibration produced no finite pixels. Continue with the raw image.")
    cache.mkdir(parents=True, exist_ok=True)
    preview_header = header.copy()
    preview_header.add_history("Exoplanet World CCDProc DISPLAY ONLY calibration; original EXOTIC input unchanged")
    fits.writeto(image, calibrated, preview_header, overwrite=True)
    for name, master in masters.items():
        master.write(cache / f"master-{name}.fits", overwrite=True)
    inventory.update(applied=steps, full_calibration=steps == ["bias", "dark", "flat"],
                     warnings=list(dict.fromkeys(warnings)), source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                     resampled=False, smoothed=False)
    report.write_text(json.dumps(inventory, indent=2))
    return image, inventory
