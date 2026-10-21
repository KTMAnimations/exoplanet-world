"""Read-only, bounded original-input export for browser execution."""
import hashlib
from pathlib import Path
import tempfile
import zipfile
from .storage import require_space

MAX_SOURCE = 256 * 1024**2
MAX_EXPANDED = 768 * 1024**2


def source_inputs(root: Path, data: Path):
    source = next((path for path in (data / "input.txt", data / "input.zip", root / "microobservatory.zip", root / "lco.zip")
                   if path.is_file() and not path.is_symlink()), None)
    if source is not None:
        return source, []
    dataset = root / "dataset"
    if dataset.is_symlink():
        raise ValueError("An observation input has an unsafe path.")
    files = [path for path in sorted(dataset.rglob("*")) if path.is_file() and path.suffix.lower() in {".fits", ".fit", ".fts", ".fz", ".json"}]
    if not files:
        raise ValueError("Original inputs are unavailable. Choose the original file again.")
    for path in files:
        if path.is_symlink() or not path.resolve().is_relative_to(dataset.resolve()):
            raise ValueError("An observation input has an unsafe path.")
    return None, files


def browser_source_info(root: Path, data: Path):
    """Inspect sizes without building, hashing or downloading an observation."""
    source, files = source_inputs(root, data)
    if source is not None:
        size = expanded = source.stat().st_size
        count = 1
        if source.suffix == ".zip":
            with zipfile.ZipFile(source) as archive:
                members = archive.infolist()
                count = len(members)
                expanded = sum(member.file_size for member in members)
    else:
        expanded = sum(path.stat().st_size for path in files)
        # Exact ZIP_STORED headers for these files; no archive needs to be created.
        size = expanded + 22 + sum(76 + 2 * len(path.relative_to(root / "dataset").as_posix().encode("utf-8")) for path in files)
        count = len(files)
    return {"eligible": 0 < size <= MAX_SOURCE and expanded <= MAX_EXPANDED and count <= 10000,
            "source_bytes": size, "expanded_bytes": expanded}


def browser_source(root: Path, data: Path):
    temporary = None
    try:
        source, files = source_inputs(root, data)
        if source is None:
            dataset = root / "dataset"
            if len(files) > 10000 or sum(path.stat().st_size for path in files) > MAX_SOURCE:
                raise OverflowError("This observation exceeds the 256 MiB browser limit. Choose On the server.")
            require_space(root, sum(path.stat().st_size for path in files) + 1024**2)
            temporary = tempfile.TemporaryDirectory(prefix="browser-source-", dir=root)
            source = Path(temporary.name) / "observation.zip"
            with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_STORED) as archive:
                for path in files:
                    archive.write(path, path.relative_to(dataset).as_posix())
        if source.stat().st_size > MAX_SOURCE:
            raise OverflowError("This observation exceeds the 256 MiB browser limit. Choose On the server.")
        with source.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        return source, checksum, temporary
    except Exception:
        if temporary is not None:
            temporary.cleanup()
        raise
