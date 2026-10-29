"""Portable LCO setup and provenance, without originals or machine-specific paths."""
import hashlib
import json

from .lco_equipment import setup_from_metadata
from .observing_setup import LCO_KEYS

VERSION = 1
MAX_METADATA = 16 * 1024**2
FRAME_KEYS = ("id", "filename", "target", "observed_at", "night", "site", "telescope_id", "camera",
              "filter", "exposure", "request", "proposal", "path", "bytes", "sha256")
SETUP_KEYS = ("instrument", "telescope", "observatory", "latitude", "longitude", "elevation", "filter", "width", "height")
SELECTION_KEYS = ("planet_name", "pixel_binning", "filter_name", "filter_min_nm", "filter_max_nm",
                  "latitude", "longitude", "elevation", "reference_frame", "target", "comparisons", "excluded_frames")


def read_metadata(path):
    if not path.is_file():
        return None
    if path.is_symlink() or path.stat().st_size > MAX_METADATA:
        raise ValueError("LCO package metadata needs review; the existing download is preserved.")
    return json.loads(path.read_text())


def portable_provenance(root):
    setup = read_metadata(root / "observing-setup.json")
    if not setup or setup.get("instrument") not in {"lco", "liverpool"}:
        return None
    provider = setup["instrument"]
    value = read_metadata(root / f"dataset/{provider}-provenance.json")
    if value is None:
        value = read_metadata(root / f"{provider}-provenance.json")
    if value is None:
        return None
    return {"provider": provider, "source_url": "https://archive.lco.global/" if provider == "lco" else "https://telescope.livjm.ac.uk/DataProd/", "id": value.get("id"),
            "imported_at": value.get("imported_at"),
            "files": [{key: frame[key] for key in FRAME_KEYS if key in frame} for frame in value.get("files", [])]}


def supplemental_files(root):
    metadata = read_metadata(root / "observing-setup.json")
    if not metadata or metadata.get("instrument") not in {"lco", "liverpool"}:
        return {}
    setup = {key: metadata[key] for key in SETUP_KEYS if key in metadata}
    provider = metadata["instrument"]
    from .liverpool_metadata import KEYS as LIVERPOOL_KEYS, equipment_from_metadata
    keys = LCO_KEYS if provider == "lco" else LIVERPOOL_KEYS
    setup[provider] = {key: metadata.get(provider, {})[key] for key in keys if key in metadata.get(provider, {})}
    files = {"observing-setup.json": setup}
    try:
        files["equipment.json"] = {"status": "automatic", **(setup_from_metadata(setup) if provider == "lco" else equipment_from_metadata(setup))}
    except ValueError as error:
        files["equipment.json"] = {"status": "manual", "reason": str(error), "original_setup": setup}
    provenance = portable_provenance(root)
    if provenance is not None:
        files[f"{provider}-provenance.json"] = provenance
    selection = read_metadata(root / "reduction-selection.json")
    if selection is not None:
        files["selection.json"] = {key: selection[key] for key in SELECTION_KEYS if key in selection}
        files["selection.json"]["pixel_origin"] = 0
        files["selection.json"]["staged_frames"] = [
            {key: frame[key] for key in ("source", "input", "timing") if key in frame}
            for frame in selection.get("staged_frames", [])]
    encoded = {name: (json.dumps(value, indent=2, allow_nan=False) + "\n").encode() for name, value in files.items()}
    if provider == "liverpool":
        encoded["README.txt"] = (
            "Liverpool / EXOTIC observation package\n\n"
            "AAVSO_*.txt and the light-curve/field plots are the submission products. "
            "equipment.json records the original detector and observing site. "
            "liverpool-provenance.json records the public proposal, filenames and original checksums. "
            "Retrieve originals at https://telescope.livjm.ac.uk/cgi-bin/lt_search.\n\n"
            "Liverpool pipeline calibration is preserved; no additional bias/dark/flat correction is applied. "
            "FILTER-XC retains the measured custom passband. Exposure timestamps use the original "
            "EXPTIME and DATE-OBS; selection.json records each midpoint offset. "
            "No additional shutter correction or time resampling is applied.\n"
        ).encode()
        return encoded
    encoded["README.txt"] = (
        f"{provider.upper()} / EXOTIC observation package\n\n"
        "Upload the AAVSO_*.txt report and the light-curve/field PNG images to AAVSO. "
        "The JSON files and README are supporting records, not additional observation reports.\n\n"
        "equipment.json contains the observing site and camera specifications for account setup. "
        "A manual status means the original metadata still needs equipment review. "
        "observing-setup.json preserves the original instrument identity and reviewed site/filter. "
        "selection.json records selected/excluded frames and zero-based reference-image star coordinates, when available. "
        "lco-provenance.json lists public archive frame IDs and original checksums, when available. "
        "The manifest lists every packaged file's byte count and SHA-256.\n\n"
        "Original FITS files are not included. Retrieve public frames by ID at https://archive.lco.global/. "
        "Their BANZAI science, bad-pixel mask, uncertainty and source-catalog extensions remain in the original files. "
        "BANZAI bias/dark/flat corrections are not repeated. Bad pixels are masked in derived images. "
        "EXOTIC uses its native photometry/noise model; BANZAI ERR maps are not substituted as fitting weights.\n\n"
        "Report timestamps are exposure-midpoint BJD_TDB. Read DATE_TYPE and FILTER-XC in the report for "
        "the actual time standard and fitted passband. No target-row rolling-shutter correction is applied. "
        "Historical QHY UTSTART/UTSTOP values before 2024-07-19 are unreliable and are not used as timestamps. "
        "selection.json records each retained frame's timing source and midpoint offset when available.\n\n"
        "Optional FinalParams JSON, final light-curve CSV/PDF and triangle PNG are EXOTIC outputs from this fit. "
        "They are included when retained. Missing legacy provenance or optional assets is recorded in the manifest.\n"
    ).encode()
    return encoded


def manifest(files, *, optional_missing=()):
    provider = json.loads(files.get("observing-setup.json", b"{}")).get("instrument", "lco")
    return {"version": VERSION, "provider": provider, "missing_optional": list(optional_missing),
            "files": {name: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                      for name, data in files.items()}}
