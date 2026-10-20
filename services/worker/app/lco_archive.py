"""Verify server-created LCO ZIP membership before allowing larger native imports."""
import hashlib
import json
from pathlib import Path
import re
import zipfile

METADATA_BYTES = 16 * 1024**2


def is_lco_archive(archive: Path, destination: Path) -> bool:
    return (archive.name == "lco.zip" and archive.parent.resolve() == destination.parent.resolve()
            and (archive.parent / "lco-source.json").is_file())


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
