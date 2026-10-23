"""Verify native LCO originals and legacy ZIP membership against provenance."""
import hashlib
import json
from pathlib import Path
import re
import zipfile

from .executions import check_cancelled
from .file_integrity_receipts import VerifiedInputs

METADATA_BYTES = 16 * 1024**2


def native_dataset(dataset: Path) -> bool:
    """Private importer marker; uploaded ZIP contents cannot create this sibling."""
    source = dataset.parent / "lco-source.json"
    return (dataset.name == "dataset" and not dataset.is_symlink() and source.is_file() and not source.is_symlink()
            and ((dataset / "lco-provenance.json").is_file() or (dataset.parent / "lco.zip").is_file()))


def is_lco_archive(archive: Path, destination: Path) -> bool:
    return ((archive.name == "lco.zip" and archive.parent.resolve() == destination.parent.resolve()
            and (archive.parent / "lco-source.json").is_file())
            or (archive == destination / "lco-provenance.json" and (destination.parent / "lco-source.json").is_file()))


def directory_members(archive: Path, destination: Path, cancelled=None, *, progress=None) -> bool:
    """Validate atomically published originals without making an extracted copy."""
    if archive != destination / "lco-provenance.json" or not is_lco_archive(archive, destination):
        return False
    source = destination.parent / "lco-source.json"
    if any(path.is_symlink() for path in (destination, source, archive)) or max(source.stat().st_size, archive.stat().st_size) > METADATA_BYTES:
        raise ValueError("Invalid LCO source manifest. Reimport the sequence.")
    try:
        receipts = VerifiedInputs(destination.parent)
        manifest, provenance = json.loads(source.read_text()), json.loads(archive.read_text())
        files = manifest["files"]
        if not files or provenance["id"] != manifest["id"] or len(provenance["files"]) != len(files):
            raise ValueError("LCO provenance differs from the selected sequence")
        expected = {"lco-provenance.json"}
        if progress:
            progress(0, len(files))
        for index, (selected, received) in enumerate(zip(files, provenance["files"])):
            check_cancelled(cancelled)
            name = selected["filename"]
            relative = "science/" + name
            if (not re.fullmatch(r"[A-Za-z0-9-]+-e91\.fits\.fz", name, re.I)
                    or received["id"] != selected["id"] or received["path"] != relative
                    or type(received["bytes"]) is not int or received["bytes"] <= 0
                    or not re.fullmatch(r"[a-f0-9]{64}", received["sha256"]) or relative in expected):
                raise ValueError("Invalid LCO frame provenance")
            path = destination / relative
            if path.is_symlink() or path.parent.is_symlink() or path.stat().st_size != received["bytes"]:
                raise ValueError("An original LCO frame changed. Reimport the sequence.")
            with path.open("rb") as file:
                if receipts.digest(file) != received["sha256"]:
                    raise ValueError("An LCO frame failed its integrity check. Reimport the sequence.")
            expected.add(relative)
            if progress and ((index + 1) % 20 == 0 or index + 1 == len(files)):
                progress(index + 1, len(files))
        if {path.relative_to(destination).as_posix() for path in destination.rglob("*") if path.is_file()} != expected:
            raise ValueError("LCO dataset differs from the selected sequence")
        receipts.flush()
        return True
    except (KeyError, TypeError, OSError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid LCO provenance. Reimport the sequence.") from exc


def native_members(archive: Path, destination: Path, bundle: zipfile.ZipFile) -> dict | None:
    if not is_lco_archive(archive, destination):
        return None
    source = archive.parent / "lco-source.json"
    if source.is_symlink() or source.stat().st_size > METADATA_BYTES:
        raise ValueError("Invalid LCO source manifest. Reimport the sequence.")
    try:
        manifest = json.loads(source.read_text())
        info = bundle.getinfo("lco-provenance.json")
        if info.file_size > METADATA_BYTES or info.compress_type != zipfile.ZIP_STORED:
            raise ValueError("Invalid LCO provenance")
        encoded = bundle.read(info)
        provenance = json.loads(encoded)
        files = manifest["files"]
        if not files or provenance["id"] != manifest["id"] or len(provenance["files"]) != len(files):
            raise ValueError("LCO provenance differs from the selected sequence")
        expected = {"lco-provenance.json": {"bytes": len(encoded), "sha256": hashlib.sha256(encoded).hexdigest()}}
        for selected, received in zip(files, provenance["files"]):
            name = selected["filename"]
            path = "science/" + name
            if (not re.fullmatch(r"[A-Za-z0-9-]+-e91\.fits\.fz", name, re.I)
                    or received["id"] != selected["id"] or received["path"] != path
                    or type(received["bytes"]) is not int or received["bytes"] <= 0
                    or not re.fullmatch(r"[a-f0-9]{64}", received["sha256"]) or path in expected):
                raise ValueError("Invalid LCO frame provenance")
            expected[path] = {"bytes": received["bytes"], "sha256": received["sha256"]}
        members = bundle.infolist()
        if len(members) != len(expected) or {item.filename for item in members} != set(expected):
            raise ValueError("LCO archive differs from the selected sequence")
        for item in members:
            if item.compress_type != zipfile.ZIP_STORED or item.file_size != expected[item.filename]["bytes"]:
                raise ValueError("LCO archive size differs from its provenance")
        return expected
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid LCO provenance. Reimport the sequence.") from exc
