from __future__ import annotations

import json
import os
import re
import stat
import shutil
import sys
import zipfile
import zlib
import hashlib
from collections import OrderedDict
from time import monotonic
from pathlib import Path, PurePosixPath
from threading import Event
from uuid import uuid4
from typing import Callable

import numpy as np
from astropy.io import fits
from astropy.time import Time

from .observation_settings import settings_from_header, target_metadata, SETTINGS_VERSION
from .reduction_filters import exotic_filter
from .catalog_targets import planet_host
from .models import ObservationMetadata, ReductionSelection
from .executions import check_cancelled
from .frame_checks import FRAME_CHECKS_VERSION, frame_warning
from .exposure_timing import exposure_midpoint, midpoint_header
from .image_scale import image_scale


FITS_SUFFIXES = (".fits", ".fit", ".fts", ".fits.gz", ".fit.gz", ".fts.gz", ".fits.fz")
_EMPTY_PRIMARY = fits.PrimaryHDU().header.tostring().encode("ascii")
_LIVERPOOL_HEADERS = OrderedDict()
_MAX_LIVERPOOL_HEADERS = 4096
CALIBRATION_FOLDERS = {"darks": {"dark", "darks", "cal"}, "flats": {"flat", "flats"}, "biases": {"bias", "biases"}}


def _safe_extract(archive: Path, destination: Path, cancelled: Event | None = None, *,
                  progress: Callable[[int, int], None] | None = None) -> None:
    max_files = int(os.environ.get("EXOPLANET_WORLD_MAX_ARCHIVE_FILES", "600"))
    max_unpacked = int(os.environ.get("EXOPLANET_WORLD_MAX_UNPACKED_BYTES", str(2 * 1024**3)))
    destination.mkdir(parents=True, exist_ok=True)
    declared_total = 0
    extracted_total = 0
    with zipfile.ZipFile(archive) as bundle:
        from .lco_archive import native_members
        native = native_members(archive, destination, bundle)
        if native is not None:
            #native lco zips are stored uncompressed
            max_files = len(native)
            max_unpacked = sum(item["bytes"] for item in native.values())
        members = bundle.infolist()
        if not members or len(members) > max_files:
            raise ValueError(f"ZIP must contain between 1 and {max_files} entries.")
        if progress:
            progress(0, len(members))
        for index, member in enumerate(members):
            if progress and index and index % 20 == 0:
                progress(index, len(members))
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
            if output.is_symlink():
                raise ValueError("ZIP output cannot be a symlink.")
            if member.is_dir():
                output.mkdir(parents=True, exist_ok=True)
                continue
            output.parent.mkdir(parents=True, exist_ok=True)
            if native and output.exists():
                with output.open("rb") as source:
                    from .file_integrity import file_sha256
                    digest = file_sha256(source)
                if digest != native[member.filename]["sha256"]:
                    raise ValueError("An original LCO frame changed. Reimport the sequence.")
                continue
            temporary = output.with_name(f".{output.name}.{uuid4().hex}.extracting") if native else output
            digest = hashlib.sha256()
            try:
                with bundle.open(member) as source, temporary.open("wb") as target:
                    while chunk := source.read(1024 * 1024):
                        check_cancelled(cancelled)
                        extracted_total += len(chunk)
                        if extracted_total > max_unpacked:
                            raise ValueError("ZIP expands beyond the configured size limit.")
                        from .storage import require_space
                        require_space(destination, len(chunk))
                        target.write(chunk)
                        if native:
                            digest.update(chunk)
                if native:
                    if digest.hexdigest() != native[member.filename]["sha256"]:
                        raise ValueError("An LCO frame failed its integrity check. Reimport the sequence.")
                    temporary.replace(output)
            finally:
                if native:
                    temporary.unlink(missing_ok=True)
        if progress:
            progress(len(members), len(members))


class _ScanHeaders:
    """reuse classified headers within one scan"""
    def __init__(self):
        self.saved = {}
        self.remaining_cards = 32_768

    @staticmethod
    def version(path):
        from .file_integrity_receipts import identity
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_ino:
                return identity(info)
        except (AttributeError, OSError):
            pass
        return None

    def classify(self, path):
        if not self.remaining_cards or len(self.saved) >= 512:
            return _image_header(path)
        before = self.version(path)
        header = _image_header(path)
        if before and len(header) <= self.remaining_cards and self.version(path) == before:
            self.saved[path] = (before, header)
            self.remaining_cards -= len(header)
        return header

    def read(self, path):
        saved = self.saved.pop(path, None)
        if saved and saved[0] == self.version(path):
            return saved[1].copy()
        return _image_header(path)


def _frame_kind(candidate: Path, root: Path, *, scan=None, header=None) -> str:
    master = re.fullmatch(r"master[-_ ]?(bias|dark|flat)\.(?:fits|fit|fts)(?:\.(?:gz|fz))?", candidate.name, re.I)
    if master:
        return {"bias": "biases", "dark": "darks", "flat": "flats"}[master.group(1).lower()]
    for kind, names in CALIBRATION_FOLDERS.items():
        if any(part.lower() in names for part in candidate.relative_to(root).parts[:-1]):
            return kind
    try:
        if header is None:
            header = scan.classify(candidate) if scan else _image_header(candidate)
        image_type = str(_header_value(header, ("IMAGETYP", "FRAME", "OBSTYPE"), "")).lower()
        for kind, marker in (("darks", "dark"), ("flats", "flat"), ("biases", "bias")):
            if marker in image_type:
                return kind
    except (OSError, ValueError):
        pass
    return "science"


def _zip_files(root: Path, cancelled: Event | None = None, *, scan=None):
    """classify each extracted image once per scan"""
    science = []
    calibrations = {kind: [] for kind in CALIBRATION_FOLDERS}
    for candidate in sorted(root.rglob("*")):
        check_cancelled(cancelled)
        if not candidate.is_file() or not candidate.name.lower().endswith(FITS_SUFFIXES):
            continue
        kind = _frame_kind(candidate, root, scan=scan)
        if kind == "science":
            science.append(candidate)
        else:
            calibrations[kind].append(candidate)
    return science, calibrations


def _science_files(root: Path) -> list[Path]:
    return _zip_files(root)[0]


def _calibration_files(root: Path, cancelled: Event | None = None, *, scan=None) -> dict[str, list[Path]]:
    files = {kind: [] for kind in CALIBRATION_FOLDERS}
    from .archive_providers import calibration_files
    #raw imports keep calibration in separate folders
    archived = calibration_files(root)
    for candidate in sorted(root.rglob("*")) if archived is None else archived:
        check_cancelled(cancelled)
        if candidate.is_file() and candidate.name.lower().endswith(FITS_SUFFIXES):
            kind = _frame_kind(candidate, root, scan=scan)
            if kind in files:
                files[kind].append(candidate)
    return files


def _header_value(header: fits.Header, names: tuple[str, ...], default: object = None) -> object:
    for name in names:
        if name in header and header[name] not in (None, ""):
            return header[name]
    return default


def _stage_archive_input(prepared, destination, report, header, shape, inputs, liverpool_budget):
    """stage one verified original without copying pixels"""
    root = destination.parent.parent
    liverpool = (liverpool_budget and prepared.parent == root / "dataset" / "science"
                 and report.get("existing_calibration") and report.get("unchanged_pixels")
                 and not report.get("applied") and not report.get("on_demand"))
    if liverpool:
        from .liverpool_metadata import is_liverpool
        liverpool = is_liverpool(header)
    if not liverpool and not report.get("on_demand"):
        return False
    staged = fits.PrimaryHDU(np.broadcast_to(np.float64(0), shape), header).header
    entry = {"source": prepared.relative_to(root).as_posix(), "sha256": report["source_sha256"],
             "bytes": prepared.stat().st_size, "header": staged.tostring()}
    if liverpool:
        entry["provider"] = "liverpool"
        if len(json.dumps({destination.name: entry})) > liverpool_budget:
            return False
    #empty placeholders require the verified reader
    from .storage import require_space
    require_space(destination.parent, 32768)
    with destination.open("xb") as target:
        if target.write(_EMPTY_PRIMARY) != len(_EMPTY_PRIMARY):
            raise OSError("Could not prepare the EXOTIC image.")
    inputs[destination.name] = entry
    return True


def _stage_browser_calibration(prepared, destination, report, header, shape):
    """reuse private browser pixels before cache eviction"""
    if sys.platform != "emscripten" or not report.get("applied") or report.get("unchanged_pixels"):
        return False
    cache = destination.parent.parent / "preview-calibration"
    key = report.get("cache_key", "")
    if (not re.fullmatch("[a-f0-9]{64}", key) or prepared != cache / key / "reference.fits"
            or cache.is_symlink() or prepared.parent.is_symlink() or prepared.is_symlink()
            or prepared.stat().st_nlink != 1):
        return False
    #accept only unscaled primary images
    with fits.open(prepared, memmap=False) as hdus:
        product = hdus[0]
        if (len(hdus) != 1 or product.shape != shape or product.header.get("BITPIX") != -64
                or any(k in product.header for k in ("BSCALE", "BZERO", "CHECKSUM", "DATASUM", "BLANK"))):
            return False
        info = product.fileinfo()
        if prepared.stat().st_size != info["datLoc"] + info["datSpan"]:
            return False
    #preserve byte offset of first pixel
    staged = fits.PrimaryHDU(np.broadcast_to(np.float64(0), shape), header)
    encoded = staged.header.tostring().encode("ascii")
    if len(encoded) != info["datLoc"]:
        return False
    prepared.replace(destination)
    with destination.open("r+b") as target:
        if target.write(encoded) != len(encoded):
            raise OSError("Could not finish preparing the EXOTIC image.")
    return True


def _liverpool_gzip(path: Path) -> bool:
    if not isinstance(path, Path) or not path.name.endswith(".fits.gz") or path.parent.name != "science":
        return False
    from .archive_providers import archive_dataset, filename_pattern
    if not filename_pattern("liverpool").fullmatch(path.name):
        return False
    if sys.platform == "emscripten" and path.is_symlink():
        #verified download before the archive manifest
        from .file_integrity import browser_verified
        return str(path.resolve()) in browser_verified
    return archive_dataset(path.parent.parent) == "liverpool"


def _liverpool_primary(path: Path, receipt=None):
    """skip inflating verified single image archives"""
    import gzip
    import io
    from .liverpool_metadata import is_liverpool
    try:
        with path.open("rb") as raw:
            key = None
            if sys.platform == "emscripten":
                from .file_integrity import browser_verified
                from .file_integrity_receipts import identity
                verified = browser_verified.get(str(path.resolve()))
                if verified and (stat := os.fstat(raw.fileno())).st_size == verified[0]:
                    key = (path, identity(stat), verified[1])
                    if cached := _LIVERPOOL_HEADERS.get(key):
                        _LIVERPOOL_HEADERS.move_to_end(key)
                        return fits.Header.fromfile(io.BytesIO(zlib.decompress(cached)))
            with gzip.GzipFile(fileobj=raw) as source:
                prefix = io.BytesIO(source.read(8 * 2880))
            header = fits.Header.fromfile(prefix)
            if not header.get("SIMPLE") or header.get("NAXIS") != 2 or not is_liverpool(header):
                return None
            raw.seek(-4, 2)
            if prefix.tell() + header.data_size_padded != int.from_bytes(raw.read(4), "little"):
                return None
            #otherwise check for multiple gzip members
            if key is None or key != receipt:
                raw.seek(1)
                tail = b""
                while chunk := raw.read(1024**2):
                    if re.search(rb"\x1f\x8b\x08[\x00-\x1f]", tail + chunk):
                        return None
                    tail = chunk[-3:]
            if key is not None:
                #bound packed headers to 32 mib
                packed = zlib.compress(prefix.getbuffer()[:prefix.tell()], 1)
                if len(packed) <= 8192:
                    _LIVERPOOL_HEADERS[key] = packed
                    if len(_LIVERPOOL_HEADERS) > _MAX_LIVERPOOL_HEADERS:
                        _LIVERPOOL_HEADERS.popitem(last=False)
            return header
    except (OSError, ValueError, EOFError, TypeError, KeyError):
        return None


def _image_header(path: Path, *, primary_receipt=None) -> fits.Header:
    if _liverpool_gzip(path):
        header = _liverpool_primary(path, primary_receipt)
        if header is not None:
            from .color_camera import bayer_pattern
            bayer_pattern(header)
            return header
    with fits.open(path, memmap=False) as hdus:
        from .lco_pixels import is_banzai, banzai_structure
        if "SCI" in hdus and is_banzai(hdus["SCI"].header):
            return banzai_structure(hdus)[1]
        for hdu in hdus:
            if isinstance(hdu, (fits.PrimaryHDU, fits.ImageHDU, fits.CompImageHDU)) and hdu.header.get("NAXIS") == 2:
                if is_banzai(hdu.header):
                    return banzai_structure(hdus)[1]
                from .color_camera import bayer_pattern
                bayer_pattern(hdu.header)
                return hdu.header.copy()
    raise ValueError("Only two-dimensional FITS images are supported. Color data requires a separate demosaicing workflow.")


def _gain_groups(headers: dict[str, fits.Header]) -> list[dict[str, int]]:
    """label numeric gains without rereading images"""
    groups = []
    for key in ("GAIN", "CCDGAIN"):
        labels, membership = {}, {}
        for path, header in headers.items():
            value = header.get(key)
            if type(value) is int or (type(value) is float and np.isfinite(value)):
                membership[path] = labels.setdefault(value, len(labels))
        if len(labels) > 1:
            groups.append(membership)
    return groups


def calibration_mismatch(header: fits.Header, science: fits.Header, kind: str) -> str | None:
    """known header conflicts for preview and exotic"""
    if (header.get("NAXIS1"), header.get("NAXIS2")) != (science.get("NAXIS1"), science.get("NAXIS2")):
        return "different image dimensions"
    from .color_camera import bayer_pattern
    left_pattern, right_pattern = bayer_pattern(header), bayer_pattern(science)
    if left_pattern and right_pattern and left_pattern != right_pattern:
        return "different Bayer pattern"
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
    dataset: Path, retained_frames: list[dict], cancelled: Event | None = None, *, skipped: list[dict] | None = None,
    known_headers: dict[str, fits.Header] | None = None,
) -> dict[str, list[Path]]:
    """use calibrations matching every kept frame"""
    if not dataset.is_dir():
        raise ValueError("The extracted observation is unavailable. Inspect the upload again.")
    scan = _ScanHeaders()
    files = _calibration_files(dataset, cancelled, scan=scan)
    if not any(files.values()):
        return files
    if not retained_frames:
        return {kind: [] for kind in files}
    science_headers = []
    for frame in retained_frames:
        check_cancelled(cancelled)
        try:
            name = frame["path"]
            header = known_headers.get(name) if known_headers else None
            science_headers.append((name, header if header is not None else scan.read(dataset / name)))
        except (OSError, ValueError) as exc:
            raise ValueError(f"Cannot read retained science frame {frame['path']}.") from exc
    compatible = {kind: [] for kind in files}
    omitted = skipped if skipped is not None else []
    for kind, candidates in files.items():
        for candidate in candidates:
            check_cancelled(cancelled)
            name = candidate.relative_to(dataset).as_posix()
            try:
                header = scan.read(candidate)
            except (OSError, ValueError):
                omitted.append({"file": name, "kind": kind, "reason": "unreadable or unsupported FITS calibration"})
                continue
            for science_name, science_header in science_headers:
                reason = calibration_mismatch(header, science_header, {"darks": "dark", "flats": "flat", "biases": "bias"}[kind])
                if reason:
                    omitted.append({"file": name, "kind": kind, "reason": f"{reason} compared with {science_name}"})
                    break
            else:
                compatible[kind].append(candidate)
    return compatible


def calibration_review(dataset: Path, frames: list[dict], cancelled: Event | None = None) -> dict:
    skipped = []
    files = validate_calibration_inputs(dataset, frames, cancelled, skipped=skipped)
    return {"counts": {kind: len(group) for kind, group in files.items()}, "skipped": skipped}


def _frame_time(header: fits.Header) -> float:
    return float(exposure_midpoint(header).time.utc.jd)


def _inspected_warnings(job: Path) -> dict:
    """reuse saved pixel checks for same image"""
    try:
        review = json.loads((job / "observation-review.json").read_text())
        if review.get("frame_checks_version") != FRAME_CHECKS_VERSION:
            return {}
        return {(frame["path"], frame["width"], frame["height"], frame["jd"]): frame["warning"]
                for frame in review["frames"] if frame.get("error") is None and "warning" in frame
                and (frame["warning"] is None or isinstance(frame["warning"], str))}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _number(header: fits.Header, names: tuple[str, ...]):
    #pixel scale and exposure need valid headers
    value = _header_value(header, names)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) and number > 0 else None


def noirlab_note(reference, dataset: Path | None) -> str:
    """aavso observing text for noirlab imports"""
    from .noirlab import PROVENANCE
    from .noirlab_metadata import acknowledgement, profile_for
    profile = profile_for(reference)
    proposal = str(reference.get("DTPROPID") or "").strip()
    damaged = len(json.loads((dataset / PROVENANCE).read_text()).get("damaged", [])) if dataset else 0
    return (f" Public NOIRLab Astro Data Archive data from the {profile['telescope']} {profile['camera']}"
            f"{f' (proposal {proposal})' if proposal else ''}; raw frames calibrated here with the archive's bias and flat"
            " frames; overscan removed."
            + (f" {damaged} archived science {'frame' if damaged == 1 else 'frames'} could not be decoded from NOIRLab's copy"
               f" and {'was' if damaged == 1 else 'were'} left out." if damaged else "")
            + f" {acknowledgement()} Source: https://astroarchive.noirlab.edu/.")


def prepare_observation(
    *, archive: Path, dataset: Path, output: Path, observer_code: str,
    build_initialization: bool = True, selection: ReductionSelection | None = None,
    cancelled: Event | None = None,
    inspection_progress: Callable[[float, str], None] | None = None,
    lco_headers: dict[str, fits.Header] | None = None,
    raw_checks: dict[str, tuple[fits.Header | None, str | None]] | None = None,
) -> ObservationMetadata:
    check_cancelled(cancelled)
    from .lco_archive import directory_members as lco_members, is_lco_archive
    from .file_integrity_receipts import identity
    from .archive_inputs import directory_members
    from .archive_providers import PROVIDERS, archive_dataset
    provider = archive_dataset(dataset)
    #archive imports keep science frames in dataset
    native = is_lco_archive(archive, dataset) or provider is not None
    calibrated = native and (provider is None or PROVIDERS[provider]["calibrated"])
    next_update = 0.

    def report_count(completed, total):
        nonlocal next_update
        if not lco_headers and not raw_checks:
            return True
        #always report stage boundaries
        now = monotonic()
        if 0 < completed < total and now < next_update:
            return False
        next_update = now + 2.
        return True

    def verified(completed, total):
        if inspection_progress and report_count(completed, total):
            inspection_progress(.4 * (completed / total), f"Verifying imported FITS {completed} of {total}")
    verified_warnings, verified_primary = {}, {}
    if not lco_members(archive, dataset, cancelled, progress=verified) and not directory_members(
            archive, dataset, cancelled, progress=verified, verified_warnings=verified_warnings, verified_primary=verified_primary):
        _safe_extract(archive, dataset, cancelled, progress=lambda completed, total:
                      inspection_progress(.4 * completed / total, f"Extracting files {completed} of {total}")
                      if inspection_progress else None)
    if inspection_progress:
        inspection_progress(.4, "Checking calibration frames")
    scan = None
    if native:
        science = sorted(file for file in (dataset / "science").iterdir() if file.is_file())
        calibration_files = _calibration_files(dataset, cancelled)
    else:
        scan = _ScanHeaders()
        science, calibration_files = _zip_files(dataset, cancelled, scan=scan)
    if not science:
        raise ValueError("The ZIP does not contain any science FITS images.")
    frames = []
    headers = {}
    #browser mounts immutable verified source files
    known = headers if sys.platform == "emscripten" and provider else None
    timings = {}
    inspected = _inspected_warnings(output.parent) if build_initialization and not calibrated else {}
    if inspection_progress:
        inspection_progress(.4, f"Reading FITS headers 0 of {len(science)}")
    for index, image in enumerate(science):
        check_cancelled(cancelled)
        if inspection_progress and index and index % 20 == 0 and report_count(index, len(science)):
            inspection_progress(.4 + .6 * index / len(science), f"Reading FITS headers {index} of {len(science)}")
        relative = image.relative_to(dataset).as_posix()
        try:
            from .color_camera import bayer_pattern
            key = identity(image.lstat()) if raw_checks or lco_headers else None
            checked = raw_checks.get(key) if raw_checks and provider in {"noirlab", "liverpool", "eso"} else None
            header = checked[0] if checked else lco_headers.get(key) if lco_headers else None
            if header is None and relative in verified_primary:
                header = _image_header(image, primary_receipt=verified_primary[relative])
            elif header is None:
                header = scan.read(image) if scan else _image_header(image)
            elif checked:
                bayer_pattern(header)
        except (OSError, ValueError, KeyError):
            frames.append({"path": relative, "name": image.name, "width": 0, "height": 0,
                           "observed_at": None, "jd": None, "error": "FITS image could not be read.", "warning": None})
            continue
        try:
            if build_initialization and calibrated and known is not None:
                timings[relative] = exposure_midpoint(header)
                jd = float(timings[relative].time.utc.jd)
            else:
                jd = _frame_time(header)
            headers[relative] = header
            from .lco_pixels import is_banzai
            pattern = bayer_pattern(header)
            saved = (relative, header["NAXIS1"], header["NAXIS2"], jd)
            warning = None
            if not calibrated and not is_banzai(header):
                if checked:
                    warning = checked[1]
                elif relative in verified_warnings:
                    warning = verified_warnings[relative]
                else:
                    warning = inspected[saved] if saved in inspected else frame_warning(image)
            frames.append({"path": relative, "name": image.name, "width": header["NAXIS1"],
                           "height": header["NAXIS2"], "observed_at": Time(jd, format="jd").isot,
                           "jd": jd, "error": None,
                           "warning": warning,
                           **({"bayer_pattern": pattern} if pattern else {})})
        except (OSError, ValueError, KeyError) as exc:
            reason = str(exc)
            if not reason or "\n" in reason or len(reason) > 200:
                reason = "Invalid exposure timestamp."
            frames.append({"path": relative, "name": image.name, "width": header["NAXIS1"], "height": header["NAXIS2"],
                           "observed_at": None, "jd": None, "error": f"Exposure timing error: {reason}", "warning": None})
    del scan
    if inspection_progress:
        inspection_progress(1., f"Reading FITS headers {len(science)} of {len(science)}")
    if build_initialization and provider == "liverpool" and known is not None:
        _LIVERPOOL_HEADERS.clear()
    frames.sort(key=lambda frame: (frame["jd"] is None, frame["jd"] or 0, frame["path"]))
    readable = next((frame for frame in frames if frame["error"] is None), None)
    if readable is None:
        raise ValueError("The ZIP has no readable, timestamped two-dimensional science images.")
    header = headers[readable["path"]]
    settings, settings_sources, instrument = settings_from_header(header)
    planet = settings["planet_name"]
    telescope = str(_header_value(header, ("TELESCOP", "OBSERVAT", "INSTRUME"), "Unknown telescope"))
    if str(header.get("ORIGIN", "")).upper() == "LCOGT" and header.get("SITEID") and header.get("TELID"):
        telescope = f"LCO {str(header['SITEID']).upper()} {header['TELID']}"
    from . import eso_metadata
    if eso_metadata.is_speculoos(header):
        #archive list uses same telescope name
        telescope = f"SPECULOOS-South {eso_metadata.TELESCOPES[str(header['INSTRUME']).strip().upper()][1]}"
    from . import noirlab_metadata
    if noirlab_metadata.is_noirlab(header):
        telescope = noirlab_metadata.profile_for(header)["telescope"]
    observatory = str(_header_value(header, ("OBSERVAT",), ""))
    latitude, longitude, elevation = (settings[name] for name in ("latitude", "longitude", "elevation"))
    filter_name = settings["filter_name"]
    observed = readable["observed_at"][:10]
    setup = {"telescope": telescope, "observatory": observatory, "instrument": instrument,
             "latitude": latitude, "longitude": longitude, "elevation": elevation,
             "filter": filter_name, "width": readable["width"], "height": readable["height"]}
    from .observing_setup import lco_metadata
    setup.update(lco_metadata(header))
    from .liverpool_metadata import metadata as liverpool_metadata
    setup.update(liverpool_metadata(header))
    setup.update(eso_metadata.metadata(header))
    setup.update(noirlab_metadata.metadata(header))
    from .lco_equipment import equipment_readiness
    submission_setup = equipment_readiness(setup)
    if setup.get("instrument") in {"liverpool", "eso", "noirlab"}:
        from importlib import import_module
        equipment_from_metadata = import_module(f".{setup['instrument']}_metadata", __package__).equipment_from_metadata
        try:
            submission_setup = {"status": "automatic", "camera": equipment_from_metadata(setup)["camera"]}
        except ValueError as error:
            submission_setup = {"status": "manual", "message": str(error)}
    (output.parent / "observing-setup.json").write_text(json.dumps(setup, indent=2), encoding="utf-8")
    gain_groups = _gain_groups(headers)
    (output.parent / "observation-review.json").write_text(
        json.dumps({"frames": frames, "frame_checks_version": FRAME_CHECKS_VERSION, "color_review_version": 1,
                    **({"gain_groups": gain_groups} if gain_groups else {}),
                    **({"submission_setup": submission_setup} if submission_setup else {}),
                    "settings": settings, "settings_sources": settings_sources, "settings_version": SETTINGS_VERSION, "telescope": telescope,
                    "target_metadata": target_metadata(headers.values()),
                    "calibrations": {kind: bool(files) for kind, files in calibration_files.items()}}, indent=2), encoding="utf-8")
    initialization_path = output.parent / "inits.json"
    if build_initialization:
        if selection is None:
            raise ValueError("Select the target and comparison stars before starting EXOTIC.")
        included = validate_selection(selection, frames)
        first_header = headers[included[0]["path"]]
        for frame in included[1:]:
            reason = calibration_mismatch(headers[frame["path"]], first_header, "flat")
            if reason:
                raise ValueError(f"Retained science frames have {reason}; reduce each detector/filter group separately.")
        skipped_calibrations = []
        calibration_files = validate_calibration_inputs(dataset, included, cancelled, skipped=skipped_calibrations,
                                                       known_headers=known)
        calibration_report = {"counts": {kind: len(files) for kind, files in calibration_files.items()}, "skipped": skipped_calibrations}
        reference = headers[selection.reference_frame]
        from .liverpool_metadata import is_liverpool, is_rise, validate_selection as validate_liverpool
        from .eso_metadata import is_speculoos, validate_selection as validate_eso
        from .noirlab_metadata import is_noirlab, validate_selection as validate_noirlab
        for frame in included:
            if is_liverpool(headers[frame["path"]]):
                validate_liverpool(headers[frame["path"]], selection)
            if is_speculoos(headers[frame["path"]]):
                validate_eso(headers[frame["path"]], selection)
            if is_noirlab(headers[frame["path"]]):
                validate_noirlab(headers[frame["path"]], selection)
        from .color_camera import bayer_pattern
        patterns = {bayer_pattern(headers[frame["path"]]) for frame in included}
        if len(patterns) != 1:
            raise ValueError("Retained science frames must have the same Bayer pattern or all be monochrome")
        pattern = patterns.pop()
        if pattern and not selection.green_channel_confirmed:
            raise ValueError("Confirm green-channel color-camera reduction and the filter before starting EXOTIC")
        from .star_reference import reduction_coordinates
        registration = {}
        if inspection_progress:
            inspection_progress(1., "Mapping selected stars to the first retained image")
        target, comparisons = reduction_coordinates(dataset, selection, included[0], registration=registration)
        planet = selection.planet_name.strip()
        if not planet_host(planet):
            raise ValueError("Confirm a complete planet designation (for example HAT-P-32 b or TOI-836.01).")
        from .planet_parameters import require_parameters
        planetary_parameters = require_parameters(planet, selection.planetary_parameters)
        #calibrate private copies before exotic reads them
        from .calibration import CalibrationSession, calibration_header
        from .airmass_headers import frozen_airmass_keys, frozen_airmass_note, without_keys
        if is_rise(reference):
            #rise frames use geometric midpoint calculation
            frozen_airmass = ()
            airmass_note = " RISE airmass calculated from the target coordinates, Liverpool site and each UTC exposure midpoint."
        else:
            frozen_airmass = frozen_airmass_keys([headers[frame["path"]] for frame in included],
                                                 [frame["jd"] for frame in included])
            airmass_note = frozen_airmass_note(frozen_airmass)
        calibrator = CalibrationSession(dataset, science_headers=known)
        liverpool_budget = 0
        if known and provider == "liverpool" and 0 < len(included) <= 10000:
            #bound manifest within existing reader limits
            liverpool_budget = (256 * 1024**2 - 4096) // len(included)
        staged = output.parent / "science-input"
        if staged.exists():
            shutil.rmtree(staged)
        staged.mkdir()
        staged_frames = []
        lazy_inputs = {}
        if inspection_progress:
            inspection_progress(1., f"Preparing EXOTIC images 0 of {len(included)}")
        for index, frame in enumerate(included):
            check_cancelled(cancelled)
            name = f"{index:06d}.fits"
            from .calibration import read_image
            prepared, report = calibrator.prepare({"reference_file": frame["path"], "revision": "reduction"})
            original = known is not None and prepared == dataset / frame["path"]
            source_header = known[frame["path"]] if original else _image_header(prepared)
            timing = timings.pop(frame["path"], None) if original else None
            timing = timing or exposure_midpoint(source_header)
            staged_header = without_keys(midpoint_header(calibration_header(source_header, report), timing), frozen_airmass)
            if index == 0 and is_rise(reference):
                from .rise_registration import METHOD
                #mark only recovered private copies
                staged_header.pop("EWRISERG", None)
                if registration.get("method") == METHOD:
                    staged_header["EWRISERG"] = METHOD
            from .storage import require_space
            shape = (frame["height"], frame["width"])
            linked = _stage_archive_input(prepared, staged / name, report, staged_header, shape, lazy_inputs, liverpool_budget)
            if not linked and not _stage_browser_calibration(prepared, staged / name, report, staged_header, shape):
                pixels, _ = read_image(prepared)
                require_space(staged, pixels.nbytes + 16384)
                fits.writeto(staged / name, pixels, staged_header, overwrite=True)
            report["display_only"] = False
            staged_frames.append({"source": frame["path"], "input": name,
                                  "timing": timing.manifest(), "calibration": report})
            if inspection_progress and ((index + 1) % 20 == 0 or index + 1 == len(included)):
                inspection_progress(1., f"Preparing EXOTIC images {index + 1} of {len(included)}")
        if inspection_progress:
            inspection_progress(1., "Writing EXOTIC configuration")
        if lazy_inputs:
            (staged / "lco-inputs.json").write_text(json.dumps({"version": 1, "files": lazy_inputs}))
        calibration_root = output.parent / "calibration-input"
        if calibration_root.exists():
            shutil.rmtree(calibration_root)
        calibration_report.update(engine="CCDProc", policy_version=3, applied_before_exotic=True)
        output.mkdir(parents=True, exist_ok=True)
        filter_label, filter_min, filter_max = exotic_filter(selection.filter_name, selection.filter_min_nm, selection.filter_max_nm)
        initialization = {
            "user_info": {
                "Directory with FITS files": str(staged), "Directory to Save Plots": str(output),
                "Directory of Flats": None,
                "Directory of Darks": None,
                "Directory of Biases": None,
                "AAVSO Observer Code (blank if none)": observer_code,
                "Secondary Observer Codes (blank if none)": "",
                "Observation date": included[0]["observed_at"][:10],
                "Obs. Latitude": f"{selection.latitude:+.6f}",
                "Obs. Longitude": f"{selection.longitude:+.6f}",
                "Obs. Elevation (meters)": selection.elevation,
                "Camera Type (CCD or DSLR)": "DSLR" if pattern else "CCD", "Pixel Binning": selection.pixel_binning,
                "Filter Name (aavso.org/filters)": filter_label,
                "Observing Notes": f"User-selected stars; {len(selection.excluded_frames)} frames excluded before EXOTIC. Original filter: {selection.filter_name.strip()}. Reduced with Exoplanet World.{airmass_note}",
                "Plate Solution? (y/n)": "n", "Add Comparison Stars from AAVSO? (y/n)": "n",
                "Target Star X & Y Pixel": target,
                "Comparison Star(s) X & Y Pixel": comparisons,
                "Demosaic Format": pattern, "Demosaic Output": "green" if pattern else None,
            },
            "planetary_parameters": planetary_parameters or {"Planet Name": planet, "Host Star Name": planet_host(planet)},
            "optional_info": {
                "Pre-reduced File:": None, "Pre-reduced File Time Format (BJD_TDB, JD_UTC, MJD_UTC)": None,
                "Pre-reduced File Units of Flux (flux, magnitude, millimagnitude)": None,
                "Comparison Star used in Photometry (leave blank if none)": None,
                "Filter Minimum Wavelength (nm)": filter_min,
                "Filter Maximum Wavelength (nm)": filter_max,
                "Pixel Scale (Ex: 5.21 arcsecs/pixel)": selection.pixel_scale or image_scale(reference),
                "Exposure Time (s)": _number(reference, ("EXPTIME", "EXPOSURE", "EXP")),
            },
        }
        if selection.mid_transit is not None:
            #transit must fall inside the frame times
            times = [frame["jd"] for frame in included if frame.get("jd")]
            if not times or not min(times) - .01 <= selection.mid_transit <= max(times) + .01:
                raise ValueError("The chosen mid-transit time is outside the retained frames.")
            initialization["exoplanet_world_mid_transit"] = {"bjd_tdb": selection.mid_transit,
                "uncertainty": selection.mid_transit_uncertainty, "source": selection.mid_transit_source}
            period = ""
            if selection.mid_transit_period is not None:
                initialization["exoplanet_world_mid_transit"].update(period=selection.mid_transit_period,
                    period_uncertainty=selection.mid_transit_period_uncertainty)
                period = f" and period prior to {selection.mid_transit_period!r} +/- {selection.mid_transit_period_uncertainty!r} d"
            initialization["user_info"]["Observing Notes"] += (
                f" Mid-transit prior set by the observer to {selection.mid_transit:.6f} +/- {selection.mid_transit_uncertainty:.6f} BJD_TDB{period}"
                f" ({selection.mid_transit_source}); all other planet parameters are NASA's.")
        if planetary_parameters:
            initialization["exoplanet_world_parameter_source"] = "observer"
            initialization["user_info"]["Observing Notes"] += " Candidate fit parameters supplied by the observer after reviewing catalog values, manual entries or an EXOTIC initialization JSON."
            if selection.planetary_parameter_sources:
                initialization["exoplanet_world_parameter_sources"] = selection.model_dump(mode="json", exclude_none=True)["planetary_parameter_sources"]
                initialization["user_info"]["Observing Notes"] += " Public catalog sources are retained in the initialization JSON."
        if is_liverpool(reference):
            initialization["user_info"]["Observing Notes"] += (
                f" Public Liverpool Telescope archive; pipeline calibration preserved. Proposal {reference.get('PROPID', 'unknown')};"
                f" {reference.get('INSTRUME')}; original filters {reference.get('FILTER1')}/{reference.get('FILTER2')}/{reference.get('FILTER3')}."
            )
            if str(reference.get("INSTRUME", "")).upper() == "RISE":
                initialization["user_info"]["Observing Notes"] += (
                    " Original RISE OG515+KG5 filter; custom FWHM from SCHOTT reference transmissions."
                    " Original FITS UTC timestamps and nominal EXPTIME retained; published RISE integration excess is 18 ms"
                    " and individual timestamps have approximately 90 ms accuracy. No time interpolation applied."
                )
        if is_speculoos(reference):
            from .eso_metadata import acknowledgement
            initialization["user_info"]["Observing Notes"] += (
                f" Public ESO archive data from {reference.get('INSTRUME')}; raw frames calibrated here with the archive's"
                f" bias, dark and flat frames; overscan rows removed. {acknowledgement(reference.get('ESO OBS PROG ID'))}"
                " Source: https://archive.eso.org/."
            )
        if is_noirlab(reference):
            initialization["user_info"]["Observing Notes"] += noirlab_note(reference, dataset if provider == "noirlab" else None)
        if str(reference.get("ORIGIN", "")).upper() == "LCOGT":
            initialization["user_info"]["Observing Notes"] += (
                f" Public LCO archival data; BANZAI calibration preserved. Proposal {reference.get('PROPID', 'not recorded')};"
                f" request {reference.get('REQNUM', 'not recorded')}. Source: https://archive.lco.global/."
            )
        initialization_path.write_text(json.dumps(initialization, indent=2), encoding="utf-8")
        (output.parent / "reduction-selection.json").write_text(
            json.dumps({**selection.model_dump(mode="json"), "staged_frames": staged_frames,
                        "calibration": calibration_report, "star_registration": registration}, indent=2), encoding="utf-8")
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
    if selection.reference_frame in selection.excluded_frames:
        raise ValueError("The star-selection frame must be retained.")
    width, height = included[0]["width"], included[0]["height"]
    if any(frame["width"] != width or frame["height"] != height for frame in included):
        raise ValueError("Retained science frames must have matching image dimensions.")
    if any(x >= width or y >= height for x, y in [selection.target, *selection.comparisons]):
        raise ValueError("Star coordinates must be inside the reference image.")
    return included


def refresh_review_settings(dataset: Path, review: dict) -> dict:
    """refresh autofill in memory only"""
    setup_path = dataset.parent / "observing-setup.json"
    if setup_path.is_file():
        from .lco_equipment import equipment_readiness
        setup = json.loads(setup_path.read_text())
        submission_setup = equipment_readiness(setup)
        if submission_setup:
            review = {**review, "submission_setup": submission_setup}
        if setup.get("instrument") == "noirlab" and isinstance(setup.get("noirlab"), dict):
            from .noirlab_metadata import is_noirlab
            if is_noirlab(setup["noirlab"]):
                review = {**review, "noirlab_layout": setup["noirlab"]["NLLAYOUT"]}
    if review.get("settings_version") == SETTINGS_VERSION and "target_metadata" in review:
        return review
    readable = next((frame for frame in review["frames"] if frame.get("error") is None), None)
    if readable is None:
        return {**review, "settings_sources": {}}
    source = (dataset / readable["path"]).resolve()
    if not source.is_relative_to(dataset.resolve()):
        raise ValueError("The settings reference is outside this observation.")
    header = _image_header(source)
    settings, sources, _ = settings_from_header(header)
    return {**review, "settings": settings, "settings_sources": sources, "settings_version": SETTINGS_VERSION,
            "target_metadata": target_metadata([header])}
