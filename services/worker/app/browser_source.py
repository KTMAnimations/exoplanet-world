"""Read-only, bounded original-input export for browser execution."""
import hashlib
from pathlib import Path
import tempfile
import zipfile
from .storage import require_space

BROWSER_EXPANDED_LIMIT = 768 * 1024**2


class SourceUnavailableError(ValueError):
    pass


def source_inputs(root: Path, data: Path):
    source = next((path for path in (data / "input.txt", data / "input.zip", root / "microobservatory.zip", root / "lco.zip")
                   if path.is_file() and not path.is_symlink()), None)
    if source is not None:
        return source, []
    dataset = root / "dataset"
    if dataset.is_symlink():
        raise ValueError("An observation input has an unsafe path.")
    files = [path for path in sorted(dataset.rglob("*")) if path.is_file() and (path.suffix.lower() in {".fits", ".fit", ".fts", ".fz", ".json"} or path.name.lower().endswith((".fits.gz", ".fit.gz", ".fts.gz")))]
    if not files:
        raise SourceUnavailableError("Original inputs are unavailable. Choose the original file again.")
    for path in files:
        if path.is_symlink() or not path.resolve().is_relative_to(dataset.resolve()):
            raise ValueError("An observation input has an unsafe path.")
    return None, files


def browser_source(root: Path, data: Path):
    temporary = None
    try:
        source, files = source_inputs(root, data)
        if source is None:
            dataset = root / "dataset"
            if len(files) > 10000:
                raise OverflowError("This observation has too many input files for browser export.")
            expanded = sum(path.stat().st_size for path in files)
            if expanded > BROWSER_EXPANDED_LIMIT:
                raise OverflowError(
                    f"This sequence contains {expanded / 1024**3:.1f} GiB of input files, exceeding the browser's 768 MiB limit. "
                    "Use server execution for this observation or select a smaller sequence."
                )
            require_space(root, expanded + 1024**2)
            temporary = tempfile.TemporaryDirectory(prefix="browser-source-", dir=root)
            source = Path(temporary.name) / "observation.zip"
            with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_STORED) as archive:
                for path in files:
                    archive.write(path, path.relative_to(dataset).as_posix())
        with source.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        return source, checksum, temporary
    except Exception:
        if temporary is not None:
            temporary.cleanup()
        raise
