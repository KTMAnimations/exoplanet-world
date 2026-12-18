"""Portable result bundles. Raw observations and executable formats never cross this boundary."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import zipfile
from datetime import date

from .archive_providers import PROVENANCE

BUNDLE_VERSION = 1
MAX_FILES = 2500
MAX_BYTES = 512 * 1024**2
ROOT_FILES = {"inits.json", "observing-setup.json", "reduction-selection.json", "photometry-review.json",
              "exotic.log", "quick-look.json", "submission.zip", "browser-execution.json", *PROVENANCE, "sampling-protocol.json", "science-protocol.json"}
OUTPUT_SUFFIXES = {".png", ".jpg", ".jpeg", ".json", ".txt", ".csv", ".pdf"}


def report_identity(path: Path) -> tuple[str, str]:
    """Check a completed report's transport/identity, without applying refit eligibility rules."""
    if path.stat().st_size > 5_000_000:
        raise ValueError("The result report exceeds 5 MB.")
    headers, times = {}, []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if line.startswith("#"):
            if "=" in line:
                key, value = line[1:].split("=", 1)
                if key in headers:
                    raise ValueError("Duplicate result report header.")
                headers[key] = value.strip()
        elif line.strip():
            fields = line.split(",")
            if len(fields) not in {4, 5}:
                raise ValueError("Malformed result measurements.")
            values = [float(value) for value in fields[:4]]
            if not all(math.isfinite(value) for value in values) or values[0] <= 0:
                raise ValueError("Non-finite result measurement.")
            if times and values[0] <= times[-1]:
                raise ValueError("Result measurement times are not increasing.")
            times.append(values[0])
    from .catalog_targets import planet_host
    if (headers.get("TYPE") != "EXOPLANET" or headers.get("DATE_TYPE") != "BJD_TDB"
            or headers.get("MEASUREMENT_TYPE") != "Rnflux" or headers.get("DELIM") != ","
            or not planet_host(headers.get("EXOPLANET_NAME", "")) or not 1 <= len(times) <= 100000):
        raise ValueError("This is not a completed EXOTIC normalized-flux report.")
    return headers.get("OBSCODE", "").upper(), headers["EXOPLANET_NAME"]


def worker_digest() -> str:
    digest = hashlib.sha256()
    directory = Path(__file__).parent
    for source in sorted([*directory.glob("*.py"), *directory.glob("*.mjs"), directory / "lco-instruments.json", directory / "lco-filters.json", directory / "planet-parameter-fields.json"]):
        digest.update(source.name.encode() + b"\0" + source.read_bytes())
    return digest.hexdigest()


def safe_result_path(name: str) -> bool:
    path = PurePosixPath(name)
    if not name or any(c in name for c in '\\:<>"|?*') or path.is_absolute() or any(part in {"", ".", ".."} for part in name.split("/")):
        return False
    if len(name) > 240 or any(ord(c) < 32 or ord(c) == 127 for c in name):
        return False
    return name in ROOT_FILES or (path.parts[0] == "output" and len(path.parts) > 1
                                  and path.suffix.lower() in OUTPUT_SUFFIXES)


def export_bundle(root: Path, destination: Path, *, job_id: str, attempt: str,
                  source_sha256: str, metadata: dict, worker_sha256: str | None = None) -> str:
    from .lco_package import portable_provenance
    provenance = portable_provenance(root)
    if provenance is not None:
        (root / f"{provenance['provider']}-provenance.json").write_text(json.dumps(provenance, indent=2, allow_nan=False))
    paths = [p for p in sorted(root.rglob("*")) if p.is_file() and not p.is_symlink()
             and safe_result_path(p.relative_to(root).as_posix())]
    if len(paths) > MAX_FILES or sum(p.stat().st_size for p in paths) > MAX_BYTES:
        raise ValueError("The result package exceeds the transfer limit; the original results remain on this computer.")
    files = {p.relative_to(root).as_posix(): {"bytes": p.stat().st_size,
             "sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in paths}
    manifest = {"version": BUNDLE_VERSION, "job_id": job_id, "attempt": attempt,
                "source_sha256": source_sha256, "exotic_version": "4.3.1",
                "worker_sha256": worker_sha256 or worker_digest(), "metadata": metadata, "files": files}
    temporary = destination.with_suffix(".partial")
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name in ["manifest.json", *files]:
                entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                entry.compress_type = zipfile.ZIP_DEFLATED
                entry.external_attr = (stat.S_IFREG | 0o600) << 16
                if name == "manifest.json":
                    archive.writestr(entry, json.dumps(manifest, sort_keys=True).encode())
                else:
                    with (root / name).open("rb") as source, archive.open(entry, "w") as target:
                        shutil.copyfileobj(source, target, 65536)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    with destination.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def validate_bundle(archive: Path, staging: Path, *, job_id: str, attempt: str,
                    source_sha256: str, observer_code: str) -> dict:
    from .models import ObservationMetadata
    from .runner import ExoticRunError, _validate_exotic_output
    with zipfile.ZipFile(archive) as bundle:
        members = bundle.infolist()
        names = [member.filename for member in members]
        if len(members) > MAX_FILES + 1 or len(names) != len(set(names)) or sum(m.file_size for m in members) > MAX_BYTES:
            raise ValueError("Invalid or oversized local result package.")
        for member in members:
            mode = member.external_attr >> 16
            if (member.filename != "manifest.json" and not safe_result_path(member.filename)
                    or member.is_dir() or stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in {0, stat.S_IFREG})
                    or member.flag_bits & 1 or member.file_size > 64 * 1024**2):
                raise ValueError("Unsupported file in local result package.")
        from .storage import require_space
        require_space(staging, sum(member.file_size for member in members))
        if "manifest.json" not in names or bundle.getinfo("manifest.json").file_size > 2 * 1024**2:
            raise ValueError("Local result manifest is missing or too large.")
        manifest = json.loads(bundle.read("manifest.json"))
        if (manifest.get("job_id") != job_id or manifest.get("attempt") != attempt
                or manifest.get("source_sha256") != source_sha256):
            raise ValueError("Result package does not match this observation.")
        if manifest.get("version") != BUNDLE_VERSION or manifest.get("exotic_version") != "4.3.1":
            raise ValueError("Unsupported result format. Keep this tab open and contact support.")
        # The bundle version defines the import contract. A worker hash records
        # which code produced the results; it is not a compatibility version or
        # an authenticity check (the producer supplies it). Comparing it with
        # today's source invalidates completed runs whenever we deploy even an
        # unrelated worker fix. Preserve the original hash as provenance and
        # validate the actual report, identity, files and checksums below.
        producer = manifest.get("worker_sha256")
        if not isinstance(producer, str) or not re.fullmatch(r"[a-f0-9]{64}", producer):
            raise ValueError("Missing or invalid result engine identifier. Keep this tab open and contact support.")
        files = manifest.get("files")
        if not isinstance(files, dict) or set(files) != set(names) - {"manifest.json"}:
            raise ValueError("The local result file manifest does not match its contents.")
        metadata = ObservationMetadata.model_validate(manifest.get("metadata"))
        if not 1 <= metadata.frame_count <= 100000 or len(metadata.target) > 80 or len(metadata.telescope) > 200 or len(metadata.observed_at) != 10:
            raise ValueError("Invalid local observation metadata.")
        date.fromisoformat(metadata.observed_at)
        for name, record in files.items():
            if not isinstance(record, dict) or record.get("bytes") != bundle.getinfo(name).file_size:
                raise ValueError("Local result file size mismatch.")
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            with bundle.open(name) as source, target.open("xb") as output:
                while chunk := source.read(65536):
                    digest.update(chunk)
                    output.write(chunk)
            if digest.hexdigest() != record.get("sha256"):
                raise ValueError("Local result checksum mismatch.")
    try:
        _validate_exotic_output(staging / "output")
    except ExoticRunError as exc:
        raise ValueError(str(exc)) from exc
    from .runner import _native_output
    report_observer, report_planet = report_identity(_native_output(staging / "output", "AAVSO_*.txt"))
    from .catalog_targets import planet_catalog_key
    if report_observer != observer_code.upper() or planet_catalog_key(report_planet) != planet_catalog_key(metadata.target):
        raise ValueError("The result report does not match the signed-in observer and selected planet.")
    from PIL import Image
    with Image.open(_native_output(staging / "output", "FinalLightCurve_*.png")) as image:
        if image.format != "PNG" or image.width * image.height > 64_000_000:
            raise ValueError("Invalid result plot.")
        image.verify()
    setup_path = staging / "observing-setup.json"
    setup = json.loads(setup_path.read_text())
    if (not isinstance(setup, dict) or not isinstance(setup.get("telescope"), str)
            or not setup["telescope"].strip() or len(setup["telescope"]) > 200):
        raise ValueError("The original observing setup is missing.")
    for key, lower, upper in (("latitude", -90, 90), ("longitude", -180, 180), ("elevation", -500, 10000),
                              ("width", 1, 16384), ("height", 1, 16384)):
        value = setup.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or not lower <= value <= upper:
            raise ValueError(f"Invalid observing setup {key}.")
    # Absolute paths on another computer are never valid server inputs.
    (staging / "inits.json").write_text(json.dumps({"planetary_parameters": {"Planet Name": metadata.target},
                                                    "user_info": {}, "optional_info": {}}))
    return {"metadata": metadata, "provenance": {key: manifest[key] for key in
            ("version", "attempt", "source_sha256", "exotic_version", "worker_sha256")}}


def import_bundle(archive: Path, root: Path, **expected):
    """Validate privately before publishing. Retries of the same transfer are idempotent."""
    from .runner import _artifacts, quality_from_output, _create_submission_package
    from .models import ReductionResult
    from .storage import require_space
    require_space(root.parent, min(MAX_BYTES, archive.stat().st_size * 5))
    root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".local-result-", dir=root.parent) as temporary:
        staging = Path(temporary)
        result = validate_bundle(archive, staging, **expected)
        quality = quality_from_output(staging / "output")
        if any(isinstance(value, (float, int)) and not math.isfinite(value) for value in quality.model_dump().values()):
            raise ValueError("Non-finite result metrics.")
        (staging / "local-execution.json").write_text(json.dumps(result["provenance"]))
        # Rebuild the download package from the verified native report and plot.
        (staging / "submission.zip").unlink(missing_ok=True)
        _create_submission_package(staging / "output")
        root.mkdir(parents=True, exist_ok=True)
        from .result_storage import restore_results
        restore_results(root)
        for name in ["output", *ROOT_FILES, "local-execution.json"]:
            old = root / name
            new = staging / name
            if old.exists():
                previous = root / "previous-attempts" / expected["attempt"]
                previous.mkdir(parents=True, exist_ok=True)
                saved = previous / name
                if saved.exists():
                    shutil.rmtree(saved) if saved.is_dir() else saved.unlink()
                old.replace(saved)
            if new.exists():
                new.replace(old)
    metadata = result["metadata"]
    metadata.initialization_path = ""
    return ReductionResult(metadata=metadata, artifacts=_artifacts(root), quality=quality)
