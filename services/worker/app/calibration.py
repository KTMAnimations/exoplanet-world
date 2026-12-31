"""shared ccdproc calibration for previews and exotic"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack, nullcontext
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import re
import sys
import tempfile
import warnings
import weakref
from functools import lru_cache
from pathlib import Path

import astropy.units as u
from importlib.metadata import PackageNotFoundError, version
import numpy as np
from astropy.io import fits
from astropy.nddata import CCDData

from .calibration_storage import process_strips
from .image_analysis import image_too_large
from .storage import require_space
from .file_lock import exclusive_file_lock
from .reference_context import reference_context
from .inspector import FITS_SUFFIXES, _header_value, _frame_kind, _image_header, _liverpool_gzip, calibration_mismatch


def _fits_source(path):
    if not _liverpool_gzip(path):
        return path
    from .lco_inputs import inflate_liverpool
    with path.open("rb") as file:
        return inflate_liverpool(file)


def read_image(path: Path, *, calibrated: bool = False, keep_uint16: bool = False, original=None) -> tuple[np.ndarray, fits.Header]:
    #no mmap, workerfs only supports bounded reads
    with fits.open(_fits_source(path), memmap=False) as hdul:
        from .lco_pixels import is_banzai, banzai_pixels
        hdu = hdul["SCI"] if "SCI" in hdul and is_banzai(hdul["SCI"].header) else next(
            (item for item in hdul if isinstance(item, (fits.PrimaryHDU, fits.ImageHDU, fits.CompImageHDU)) and item.header.get("NAXIS") == 2), None)
        width, height = (hdu.header.get("NAXIS1", 0), hdu.header.get("NAXIS2", 0)) if hdu is not None else (0, 0)
        if min(width, height) <= 0 or image_too_large(width, height, header=hdu.header):
            raise ValueError("Preview requires a two-dimensional FITS image of at most 16.8 million pixels.")
        #banzai products already calibrated, honor bpm
        if is_banzai(hdu.header):
            data, header, _, _ = banzai_pixels(hdul)
            return data, header
        #compressed decoding removes unsigned offsets
        stored = hdu.header
        unsigned = (isinstance(hdu, fits.CompImageHDU) and stored.get("BSCALE", 1) == 1
                    and (stored.get("BITPIX"), stored.get("BZERO")) in ((16, 32768), (32, 2147483648)))
        header = stored.copy() if unsigned else None
        data = hdu.data
        if header is None or data.dtype.kind != "u" or data.dtype.itemsize * 8 != header["BITPIX"]:
            header = hdu.header.copy()
        if original is not None and hdu is next((item for item in hdul if item.header.get("NAXIS") == 2), None):
            #retain original dtype for frame warnings
            original.append((data, header))
        if keep_uint16 and data is not None and data.dtype == np.uint16:
            return data, header
        return np.array(data, dtype=np.float64), header


@lru_cache(maxsize=4096)
def _header_kind(file: Path, dataset: Path, _identity: tuple) -> str:
    return _frame_kind(file, dataset)


def _kind(file: Path, dataset: Path, *, header=None) -> tuple[str | None, bool]:
    name = file.name.lower()
    master = re.fullmatch(r"master[-_ ]?(bias|dark|flat)\.(?:fits|fit|fts)(?:\.gz|\.fz)?", name)
    if master:
        return master.group(1), True
    for kind, folders in {"bias": {"bias", "biases"}, "dark": {"dark", "darks"}, "flat": {"flat", "flats"}}.items():
        if folders.intersection(part.lower() for part in file.relative_to(dataset).parts[:-1]):
            return kind, False
    #avoid rescanning headers for every frame
    if header is None:
        stat = file.stat()
        classified = _header_kind(file, dataset, (stat.st_dev, stat.st_ino, stat.st_size,
                                                  stat.st_mtime_ns, stat.st_ctime_ns))
    else:
        classified = _frame_kind(file, dataset, header=header)
    return {"biases": ("bias", False), "darks": ("dark", False), "flats": ("flat", False)}.get(classified, (None, False))


def _exposure(header: fits.Header) -> float | None:
    try:
        value = float(_header_value(header, ("EXPTIME", "EXPOSURE", "EXP")))
        return value if np.isfinite(value) and value > 0 else None
    except (ValueError, TypeError):
        return None


def _temperature_delta(header: fits.Header, science: fits.Header) -> float | None:
    #compare same temperature keyword only
    for key in ("CCD-TEMP", "CAMTEMP"):
        try:
            if key in header and key in science and float(header[key]) != -1 and float(science[key]) != -1:
                delta = abs(float(header[key]) - float(science[key]))
                if np.isfinite(delta):
                    return delta
        except (ValueError, TypeError):
            pass
    return None


def _select_darks(entries, header, bias_available, skipped, warnings):
    selected = []
    exposure = _exposure(header)
    for entry in entries:
        reason = None
        if entry["master"]:
            reason = "supplied master dark has unverified bias subtraction"
        elif entry["exposure"] is None:
            reason = "dark exposure time is missing"
        elif exposure is None:
            reason = "destination exposure time is missing"
        elif not bias_available and not np.isclose(entry["exposure"], exposure, rtol=0, atol=.001):
            reason = "no same-exposure dark; scaling requires a master bias"
        if reason:
            skipped.append({"file": entry["file"], "reason": reason})
        else:
            selected.append(entry)
    known = [entry["temperature_delta"] for entry in selected if entry["temperature_delta"] is not None]
    if known:
        nearest = min(known)
        closer = []
        for entry in selected:
            if entry["temperature_delta"] is None or entry["temperature_delta"] > nearest + .5:
                skipped.append({"file": entry["file"], "reason": "a closer-temperature dark is available"})
            else:
                closer.append(entry)
        selected = closer
        if nearest > 2:
            warnings.append(f"Closest dark temperature differs by {nearest:g} degrees. Dark correction is approximate; temperature scaling was not assumed.")
    elif selected:
        warnings.append("Detector temperature is missing; dark temperature matching cannot be verified.")
    return selected, bool(known and min(known) > 2)


def _integer_tek_window(header, role="science"):
    return (header.get("NLLAYOUT") in ("ct09m-window11", "ct09m-window21") and header.get("NLROLE") == role
            and header.get("BITPIX") == 16 and header.get("BSCALE", 1) == 1
            and header.get("BZERO", 0) in (0, 32768))


def calibration_inventory(dataset: Path, reference: dict | None = None, *, session=None, source_header=None) -> dict:
    review = reference or reference_context(dataset)
    image_header = session.header if session else _image_header
    header = source_header if source_header is not None else image_header(dataset / review["reference_file"])
    groups: dict[str, list[dict]] = {"bias": [], "dark": [], "flat": []}
    skipped, warnings = [], []
    if session:
        files = session.files
    else:
        from .archive_providers import calibration_files
        #archives verified, skip scanning science headers
        archived = calibration_files(dataset)
        files = sorted(dataset.rglob("*")) if archived is None else archived
    for file in files:
        if not file.is_file() or not file.name.lower().endswith((*FITS_SUFFIXES, ".fits.fz")):
            continue
        kind, master = _kind(file, dataset)
        if not kind:
            continue
        try:
            candidate = image_header(file)
            reason = calibration_mismatch(candidate, header, kind)
            if reason:
                skipped.append({"file": file.relative_to(dataset).as_posix(), "reason": reason})
                continue
            groups[kind].append({"file": file.relative_to(dataset).as_posix(), "master": master,
                                 "exposure": _exposure(candidate),
                                 "temperature_delta": _temperature_delta(candidate, header) if kind == "dark" else None})
        except (OSError, ValueError):
            skipped.append({"file": file.relative_to(dataset).as_posix(), "reason": "unreadable FITS calibration"})
    #prefer raw calibrations over generated masters
    for kind, entries in groups.items():
        raw = [entry for entry in entries if not entry["master"]]
        groups[kind] = raw or entries[:1]
        if not groups[kind]:
            warnings.append(f"No compatible {kind} frames in this ZIP.")
    groups["dark"], approximate = _select_darks(groups["dark"], header, bool(groups["bias"]), skipped, warnings)
    warnings += [entry["reason"] for entry in skipped if "exposure" in entry["reason"] or "master dark" in entry["reason"]]
    if skipped:
        warnings.append(f"Skipped {len(skipped)} incompatible or unreadable calibration files.")
    try:
        engine = f"CCDProc {version('ccdproc')}"
        installed = True
    except PackageNotFoundError:
        engine, installed = "CCDProc unavailable", False
        warnings.append("Calibration service unavailable. Try again later.")
    return {"reference_file": review["reference_file"], "frame_review_revision": review["revision"],
            "frames": groups, "counts": {kind: len(entries) for kind, entries in groups.items()},
            "available": installed and any(groups.values()), "warnings": warnings, "skipped": skipped,
            "engine": engine, "combine": "average", "display_only": True, "policy_version": 3,
            "approximate": approximate,
            **({"tek_flat_version": 1} if _integer_tek_window(header) else {}),
            **({"lco_banzai_version": 2} if str(header.get("ORIGIN", "")).upper() == "LCOGT" and header.get("RLEVEL") == 91 else {})}


def _ccd(data: np.ndarray) -> CCDData:
    return CCDData(data, unit=u.adu, mask=~np.isfinite(data))


@dataclass(frozen=True)
class _BanzaiFrame:
    source: Path
    header: fits.Header
    hdus: fits.HDUList


@contextmanager
def _open_banzai(source):
    """share one open file during browser measurement"""
    opened = None
    with ExitStack() as stack:
        if sys.platform == "emscripten" and source.name.lower().endswith("-e91.fits.fz"):
            from .lco_pixels import is_banzai, banzai_structure
            try:
                #retry warnings through original reads
                with warnings.catch_warnings():
                    warnings.simplefilter("error")
                    hdus = stack.enter_context(fits.open(source, memmap=False))
                    if "SCI" in hdus and is_banzai(hdus["SCI"].header):
                        opened = _BanzaiFrame(source, banzai_structure(hdus)[1], hdus)
            except (Warning, ValueError, OSError, TypeError, KeyError, MemoryError):
                pass
            if opened is None:
                stack.close()
        yield opened


class CalibrationSession:
    """bounded per job source cache"""
    def __init__(self, dataset: Path, *, science_headers=None, banzai: _BanzaiFrame | None = None):
        self._banzai = banzai
        self.dataset = dataset
        from .archive_providers import calibration_files
        #skip scanning headers for darks and flats
        archived = calibration_files(dataset)
        self.files = [file for file in (sorted(dataset.rglob("*")) if archived is None else archived) if file.is_file()
                      and file.name.lower().endswith((*FITS_SUFFIXES, ".fits.fz")) and _kind(
                          file, dataset, header=banzai.header if banzai and file == banzai.source else None)[0]]
        known = {dataset / name: header for name, header in (science_headers or {}).items()}
        self.header = lru_cache(maxsize=1024)(lambda file: known[file] if file in known else _image_header(file))
        self.read = lru_cache(maxsize=4)(read_image)
        from .file_integrity_receipts import VerifiedInputs
        receipts = VerifiedInputs(dataset.parent)

        def digest(file):
            with file.open("rb") as handle:
                return receipts.digest(handle)

        #avoid retaining masters through bound methods
        self.digest = lru_cache(maxsize=1024)(digest)
        self._check_digest = digest
        self._masters = None
        self._master_digests = {}

    def release_images(self):
        self._masters = None
        self._master_digests.clear()
        self.read.cache_clear()

    def master_digest(self, name, master):
        #reuse hashes within one calibration group
        cached = self._master_digests.get(name)
        if cached is None or cached[0]() is not master:
            digest = hashlib.sha256(json.dumps([master.data.shape, str(master.unit)]).encode())
            digest.update(np.ascontiguousarray(master.data).view(np.uint8))
            digest.update(np.ascontiguousarray(master.mask, dtype=bool).view(np.uint8))
            self._master_digests[name] = weakref.ref(master), digest.hexdigest()
        return self._master_digests[name][1]

    def prepare(self, reference, *, decoded=None):
        if decoded is not None and not self.files and sys.platform == "emscripten":
            source = self.dataset / reference["reference_file"]
            current = self._banzai
            with (nullcontext(current) if current and current.source == source else _open_banzai(source)) as opened:
                return prepare_frame(self.dataset, reference, session=self, decoded=decoded, banzai=opened)
        return prepare_frame(self.dataset, reference, session=self, decoded=decoded)

    def masters(self, frames, shape, images, exposure):
        """calibration group masters built once"""
        raw = bool(frames["dark"]) and not frames["bias"]
        selected = {kind: [[entry["file"], entry["master"], entry["exposure"]] for entry in group]
                    for kind, group in sorted(frames.items())}
        files = sorted({self.dataset / entry["file"] for group in frames.values() for entry in group})
        key = json.dumps([list(shape), selected, exposure if raw else None, images.browser_stack], sort_keys=True)
        for file in files:
            key += self.digest(file)
        if self._masters is not None and self._masters[0] == key:
            if raw and any(self._check_digest(file) != self.digest(file) for file in files):
                self.release_images()
                self.digest.cache_clear()
                self.header.cache_clear()
                raise ValueError("Calibration inputs changed during frame preparation.")
            return self._masters[1]
        self.release_images()
        built = _build_masters(self, frames, images)
        retained = 0
        if raw and built["darks"]:
            #same exposure raw dark removes bias too
            matching = [image for image, seconds, _ in built["darks"]
                        if exposure is not None and np.isclose(seconds, exposure, rtol=0, atol=.001)]
            if matching:
                dark = images.average(matching)
                uncertainty = dark.uncertainty.array if dark.uncertainty is not None else None
                for values in (dark.data, dark.mask, uncertainty):
                    if values is not None:
                        values.flags.writeable = False
                        retained += values.nbytes
                built["raw_dark"] = dark
            #drop temporary images before storage closes
            built["darks"] = [(None, seconds, header) for _, seconds, header in built["darks"]]
        if not raw or (not frames["flat"] and retained <= 32 * 1024**2):
            self._masters = (key, built)
        if images.browser_stack or raw:
            self.read.cache_clear()
        return built

    def calibrate(self, reference: dict, *, inventory=None, original=None):
        if inventory is None:
            inventory = calibration_inventory(self.dataset, reference, session=self)
        source = self.dataset / reference["reference_file"]
        header = self.header(source)
        from .lco_pixels import is_banzai
        #promote raw integers during correction
        data = None if is_banzai(header) else read_image(source, keep_uint16=True, original=original)[0]
        calibrated, report, masters = _calibrate(self, data, header, inventory)
        return np.asarray(calibrated, dtype=np.float64), header, report, masters

    def darks_for(self, header, bias_available, warnings):
        entries, skipped = [], []
        for file in self.files:
            kind, master = _kind(file, self.dataset)
            if kind != "dark":
                continue
            try:
                candidate = self.header(file)
                if calibration_mismatch(candidate, header, "dark"):
                    continue
                entries.append({"file": file.relative_to(self.dataset).as_posix(), "master": master,
                                "exposure": _exposure(candidate), "temperature_delta": _temperature_delta(candidate, header)})
            except (OSError, ValueError):
                continue
        selected, approximate = _select_darks(entries, header, bias_available, skipped, warnings)
        return selected, approximate


def _build_masters(session: CalibrationSession, frames, images):
    """masters shared by every frame of night"""
    import ccdproc
    def load(entry):
        result = session.read(session.dataset / entry["file"])
        if result[0].nbytes >= 32 * 1024**2:
            session.read.cache_clear()
        return result

    bias = None
    if frames["bias"]:
        inputs = (_ccd(load(entry)[0]) for entry in frames["bias"])
        bias = images.average(list(inputs) if len(frames["bias"]) == 1 else inputs)
    dark_warnings, darks = [], []
    for entry in frames["dark"]:
        pixels, dark_header = load(entry)
        if entry["master"]:
            #supplied master may be bias subtracted already
            dark_warnings.append("Supplied master dark skipped: use raw darks so bias subtraction can be verified.")
            continue
        exposure = entry["exposure"]
        if exposure is None:
            dark_warnings.append("Dark without a valid exposure time skipped.")
            continue
        dark = _ccd(pixels)
        if bias is not None and not _flag(dark_header, "BIASSUB"):
            dark = process_strips(lambda frame, offset: ccdproc.subtract_bias(frame, offset).divide(exposure), dark, bias)
        elif bias is not None:
            dark = dark.divide(exposure)
        elif _flag(dark_header, "BIASSUB"):
            dark_warnings.append("Bias-subtracted dark skipped: science bias cannot be removed without a master bias.")
            continue
        single = bias is not None and len(frames["dark"]) == 1
        darks.append((dark if single else images.save(dark), exposure, dark_header))
        del dark, pixels
    dark_rate = images.average([dark for dark, _, _ in darks]) if bias is not None and darks else None
    if dark_rate is not None:
        #only dark headers needed after averaging
        darks = [(None, exposure, header) for _, exposure, header in darks]
    flats, flat_reports, flat_warnings, approximate = [], [], [], False
    #build dark master once per flat exposure
    flat_dark_masters = {}
    if dark_rate is not None and len(darks) == len(frames["dark"]):
        flat_dark_masters[tuple(entry["file"] for entry in frames["dark"])] = dark_rate
    for entry in frames["flat"]:
        flat_pixels, flat_header = load(entry)
        flat = _ccd(flat_pixels)
        if not entry["master"]:
            if bias is not None and not _flag(flat_header, "BIASSUB"):
                flat = process_strips(ccdproc.subtract_bias, flat, bias)
            #flats pick their own darks
            flat_darks, flat_approximate = ([], False) if _flag(flat_header, "DARKSUB") else session.darks_for(flat_header, bias is not None, flat_warnings)
            approximate |= flat_approximate
            flat_reports.append({"file": entry["file"], "darks": [dark["file"] for dark in flat_darks],
                                 "temperature_approximation": flat_approximate})
            chosen = tuple(dark_entry["file"] for dark_entry in flat_darks)
            if chosen not in flat_dark_masters:
                corrected = []
                for dark_entry in flat_darks:
                    dark_pixels, dark_header = load(dark_entry)
                    dark = _ccd(dark_pixels)
                    if bias is not None:
                        if not _flag(dark_header, "BIASSUB"):
                            dark = process_strips(ccdproc.subtract_bias, dark, bias)
                        dark = dark.divide(dark_entry["exposure"])
                    elif _flag(dark_header, "BIASSUB"):
                        continue
                    corrected.append(images.save(dark))
                flat_dark_masters[chosen] = images.average(corrected) if corrected else None
            dark = flat_dark_masters[chosen]
            if dark is not None:
                flat = process_strips(ccdproc.subtract_dark, flat, dark,
                                      dark_exposure=(1 if bias is not None else entry["exposure"]) * u.s,
                                      data_exposure=entry["exposure"] * u.s, scale=bias is not None)
        flats.append(flat if len(frames["flat"]) == 1 else images.save(flat))
        del flat, flat_pixels
    master = normalization = None
    if flats:
        master = images.average(flats)
        flats.clear()
        minimum = 0.
        if (bias is not None and _integer_tek_window(flat_header, "flat")
                and not any(report["darks"] for report in flat_reports) and all(
                    not entry["master"] and _integer_tek_window(session.header(session.dataset / entry["file"]), role)
                    for role in ("bias", "flat") for entry in frames[role])):
            #roundoff below half an integer stack step
            minimum = .5 / (len(frames["bias"]) * len(frames["flat"]))
        valid = np.isfinite(master.data) & (master.data > minimum) & ~np.asarray(master.mask, dtype=bool)
        if not valid.any():
            raise ValueError("The corrected flat has no valid positive pixels. Continue with the raw image.")
        #mask bad flat pixels instead of clamping
        master.mask = ~valid
        master.data[~valid] = np.nan
        normalization = float(np.mean(master.data[valid]))
        #share normalized pixels across the sequence
        if sys.platform == "emscripten":
            np.divide(master.data, normalization, out=master.data)
        else:
            master = process_strips(lambda part: part.divide(normalization), master)
    return {"bias": bias, "darks": darks, "dark_rate": dark_rate, "dark_warnings": dark_warnings,
            "flat": master, "flat_normalization": normalization,
            "flat_reports": flat_reports, "flat_warnings": flat_warnings, "flat_approximate": approximate}


def _calibrate(session: CalibrationSession, data, header, inventory):
    from .calibration_storage import CalibrationImages
    if str(header.get("ORIGIN", "")).upper() == "LCOGT" and header.get("RLEVEL") == 91:
        return _calibrate_stored(session, data, header, inventory, None)
    #limit all retained browser calibration inputs
    browser_stack = (sys.platform == "emscripten" and len(session.files) <= 128
                     and len(session.files) * data.size <= 64_000_000)
    with CalibrationImages(session.dataset.parent, browser_stack=browser_stack) as images:
        return _calibrate_stored(session, data, header, inventory, images)


def _science_pixels(data, bias, dark, exposure, normalized_flat):
    """apply ccdproc masters without unused uncertainties"""
    masters = [image for image in (bias, dark, normalized_flat) if image is not None]
    if any(image.shape != data.shape or image.unit != u.adu for image in masters):
        raise ValueError("Incompatible calibration image shape or units.")
    masks = [image.mask for image in masters if image.mask is not None and image.mask.any()]
    #preserve ccdproc operation order and masks
    result = np.empty(data.shape, dtype=np.float64)
    for start in range(0, data.shape[0], 128):
        rows = slice(start, start + 128)
        output = result[rows]
        if bias is not None:
            np.subtract(data[rows], bias.data[rows], out=output)
        else:
            output[:] = data[rows]
        if dark is not None:
            correction = dark.data[rows]
            if exposure is not None:
                correction = correction * exposure
            np.subtract(output, correction, out=output)
        if normalized_flat is not None:
            np.divide(output, normalized_flat.data[rows], out=output)
        if data.dtype != np.uint16:
            output[~np.isfinite(data[rows])] = np.nan
        for mask in masks:
            output[mask[rows]] = np.nan
    return result


def _calibrate_stored(session: CalibrationSession, data, header, inventory, images):
    from .liverpool_metadata import is_liverpool, validate_header
    if is_liverpool(header):
        validate_header(header)
        steps = ["bias", "dark", "trim", "flat"] if str(header.get("INSTRUME", "")).upper() == "RISE" else ["bias", "trim", "flat"]
        inventory.update(applied=[], existing_calibration=True, existing_steps=steps,
                         full_calibration=False, resampled=False, smoothed=False)
        inventory["warnings"] = ["Liverpool pipeline calibration preserved."]
        return data, inventory, {}
    if str(header.get("ORIGIN", "")).upper() == "LCOGT" and header.get("RLEVEL") == 91:
        from .lco_pixels import banzai_pixels
        with fits.open(session.dataset / inventory["reference_file"], memmap=False) as hdus:
            data, header, steps, masked = banzai_pixels(hdus)
        inventory.update(applied=[], existing_calibration=True, existing_steps=steps, full_calibration=False,
                         masked_bad_pixels=masked, resampled=False, smoothed=False, on_demand=True)
        inventory["warnings"] = ["LCO BANZAI calibration preserved; no bias, dark or flat correction was repeated."]
        return data, inventory, {}
    if any(str(header.get(key, "")).strip().lower() in {"true", "t", "yes", "1"} for key in ("BIASSUB", "DARKSUB", "FLATCOR")):
        inventory.update(applied=[], existing_calibration=True, full_calibration=False, resampled=False, smoothed=False)
        inventory["warnings"].append("FITS header already records calibration; no further calibration was applied.")
        return data, inventory, {}
    for group in inventory["frames"].values():
        if len(group) * data.size > 32_000_000:
            raise ValueError("Calibration stack exceeds the worker memory limit.")
    frames = inventory["frames"]
    warnings = list(inventory["warnings"])
    steps, masters = [], {}
    exposure = _exposure(header)
    built = session.masters(frames, data.shape, images, exposure)
    bias, darks, dark_rate = built["bias"], built["darks"], built["dark_rate"]
    if bias is not None:
        steps.append("bias")
        masters["bias"] = bias
    warnings += built["dark_warnings"]
    if any(not any(key in candidate and key in header for key in ("CCD-TEMP", "CAMTEMP")) for _, _, candidate in darks):
        warnings.append("Detector temperature is missing for some darks; temperature matching cannot be verified.")
    if dark_rate is not None:
        masters["dark-1s"] = dark_rate

    dark = None
    if darks and exposure is None:
        warnings.append("Reference: dark subtraction skipped because exposure time is missing.")
    elif dark_rate is not None:
        dark = dark_rate
    elif darks:
        dark = built.get("raw_dark")
        if dark is None:
            warnings.append("Reference: no same-exposure dark; scaling requires a master bias.")
        else:
            masters["dark"] = dark
    if dark is not None:
        steps.append("dark")
    warnings += built["flat_warnings"]
    inventory["approximate"] |= built["flat_approximate"]
    flat_reports = deepcopy(built["flat_reports"])
    if built["flat"] is not None:
        if sys.platform != "emscripten":
            masters["flat-normalized"] = built["flat"]
        steps.append("flat")
        inventory["flat_normalization"] = built["flat_normalization"]
    calibrated = _science_pixels(data, bias, dark, exposure if dark_rate is not None else None, built["flat"])
    if not np.isfinite(calibrated).any():
        raise ValueError("Calibration produced no finite pixels. Continue with the raw image.")
    inventory.update(applied=steps, full_calibration=steps == ["bias", "dark", "flat"],
                     warnings=list(dict.fromkeys(warnings)), flat_corrections=flat_reports, resampled=False, smoothed=False)
    return calibrated, inventory, masters


def _flag(header, key):
    return str(header.get(key, "")).strip().lower() in {"true", "t", "yes", "1"}


def calibration_header(header, report):
    result = header.copy()
    for step, key in (("bias", "BIASSUB"), ("dark", "DARKSUB"), ("flat", "FLATCOR")):
        if step in report["applied"]:
            result[key] = True
    if "dark" in report["applied"]:
        #raw dark includes electronic bias
        result["BIASSUB"] = True
    result.add_history("Exoplanet World CCDProc calibration; EXOTIC calibration directories disabled")
    return result


def prepare_frame(dataset: Path, reference: dict, *, session=None, decoded=None,
                  banzai: _BanzaiFrame | None = None) -> tuple[Path, dict]:
    """cache shared calibration, originals untouched"""
    session = session or CalibrationSession(dataset)
    inventory = calibration_inventory(dataset, reference, session=session,
                                      source_header=banzai.header if banzai else None)
    source = dataset / reference["reference_file"]
    #review revision labels request only
    from .science_protocol import calibration_runtime
    inventory["numerical_runtime"] = calibration_runtime()
    signature = hashlib.sha256(json.dumps({key: value for key, value in inventory.items() if key != "frame_review_revision"}, sort_keys=True).encode())
    for file in [source, *session.files]:
        signature.update(session.digest(file).encode())
    cache = dataset.parent / "preview-calibration" / signature.hexdigest()
    cache.mkdir(parents=True, exist_ok=True)
    image, report = cache / "reference.fits", cache / "report.json"
    with exclusive_file_lock(cache / "prepare.lock"):
        if report.exists():
            saved = json.loads(report.read_text())
            if saved.get("on_demand") or saved.get("unchanged_pixels") or image.exists():
                return source if saved.get("on_demand") or saved.get("unchanged_pixels") else image, {**saved, "frame_review_revision": reference["revision"]}
        if inventory.get("lco_banzai_version"):
            #review uses masked pixels right away
            from .lco_pixels import banzai_pixels
            with (nullcontext(banzai.hdus) if banzai else fits.open(source, memmap=False)) as hdus:
                calibrated, header, steps, masked = banzai_pixels(hdus, metadata_only=decoded is None)
            if decoded is not None:
                decoded.append((calibrated, header))
            inventory.update(applied=[], existing_calibration=True, existing_steps=steps, full_calibration=False,
                             masked_bad_pixels=masked, resampled=False, smoothed=False, on_demand=True)
            inventory["warnings"] = ["LCO BANZAI calibration preserved; no bias, dark or flat correction was repeated."]
            masters = {}
        else:
            calibrated, header, inventory, masters = session.calibrate(reference, inventory=inventory,
                                                                      original=None if session.files else decoded)
        inventory["numerical_runtime"] = calibration_runtime()
        inventory["existing_steps"] = inventory.get("existing_steps", [step for step, key in (("bias", "BIASSUB"), ("dark", "DARKSUB"), ("flat", "FLATCOR")) if _flag(header, key)])
        inventory["source_sha256"] = session.digest(source)
        inventory["cache_key"] = cache.name
        inventory["unchanged_pixels"] = not inventory["applied"] and not inventory.get("masked_bad_pixels")
        #browser reuses masters directly from session
        if inventory["numerical_runtime"]["platform"] == "wasm":
            masters = {}
        shared_paths = {name: cache.parent / "masters" / f"{session.master_digest(name, master)}.fits"
                        for name, master in masters.items()}
        if not inventory["unchanged_pixels"] and not inventory.get("on_demand"):
            temporary = cache / "reference.tmp.fits"
            #existing masters require only hardlinks
            require_space(cache, calibrated.nbytes + sum(master.data.nbytes for name, master in masters.items()
                                                         if not shared_paths[name].exists()))
            product = fits.PrimaryHDU(calibrated, calibration_header(header, inventory))
            product.writeto(temporary, overwrite=True)
            temporary.replace(image)
            if decoded is not None and inventory["applied"]:
                decoded.append((calibrated, product.header.copy()))
        for name, master in masters.items():
            #store masters once, hard link names
            shared = shared_paths[name]
            shared.parent.mkdir(exist_ok=True)
            if not shared.exists():
                with tempfile.NamedTemporaryFile(dir=shared.parent, suffix=".fits", delete=False) as temporary:
                    temporary_path = Path(temporary.name)
                try:
                    master.write(temporary_path, overwrite=True)
                    temporary_path.replace(shared)
                finally:
                    temporary_path.unlink(missing_ok=True)
            destination = cache / f"master-{name}.fits"
            if not destination.exists():
                destination.hardlink_to(shared)
        temporary_report = report.with_suffix(".tmp")
        temporary_report.write_text(json.dumps(inventory, indent=2))
        temporary_report.replace(report)
        return source if inventory.get("on_demand") or inventory["unchanged_pixels"] else image, inventory


def calibrate_reference(dataset: Path, reference: dict | None = None) -> tuple[Path, dict]:
    from .liverpool_metadata import is_liverpool
    reference = reference or reference_context(dataset)
    session = CalibrationSession(dataset)
    inventory = calibration_inventory(dataset, reference, session=session)
    header = session.header(dataset / reference["reference_file"])
    #prepare validates liverpool pipeline corrections
    if not (inventory["available"] or inventory.get("lco_banzai_version") or is_liverpool(header)
            or any(_flag(header, key) for key in ("BIASSUB", "DARKSUB", "FLATCOR"))):
        if inventory["engine"] == "CCDProc unavailable":
            raise ValueError("Calibration service unavailable. Try again later.")
        if any("exposure" in entry["reason"] or "master dark" in entry["reason"] for entry in inventory["skipped"]):
            raise ValueError("No calibration could be safely applied with these files and exposure times. Use the raw image.")
        raise ValueError("This ZIP has no compatible bias, dark or flat frames. The raw preview is still usable.")
    image, inventory = session.prepare(reference)
    if not inventory["applied"] and not inventory.get("existing_calibration"):
        raise ValueError("No calibration could be safely applied with these files and exposure times. Use the raw image.")
    return image, inventory
