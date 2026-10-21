"""Read-only, bounded original-input export for browser execution."""
import hashlib
from pathlib import Path
import tempfile
import zipfile
from .storage import require_space

MAX_SOURCE = 256 * 1024**2


def browser_source(root: Path, data: Path):
    temporary = None
    try:
        source = next((path for path in (data / "input.txt", data / "input.zip", root / "microobservatory.zip", root / "lco.zip") if path.is_file() and not path.is_symlink()), None)
        if source is None:
            dataset = root / "dataset"
            if dataset.is_symlink():
                raise ValueError("An observation input has an unsafe path.")
            if not dataset.is_dir():
                raise ValueError("Original inputs are unavailable. Choose the original file again.")
            files = [path for path in sorted(dataset.rglob("*")) if path.is_file() and path.suffix.lower() in {".fits", ".fit", ".fts", ".fz", ".json"}]
            if not files:
                raise ValueError("Original inputs are unavailable. Choose the original file again.")
            if len(files) > 10000 or sum(path.stat().st_size for path in files) > MAX_SOURCE:
                raise OverflowError("This observation exceeds the 256 MiB browser limit. Choose On the server.")
            for path in files:
                if path.is_symlink() or not path.resolve().is_relative_to(dataset.resolve()):
                    raise ValueError("An observation input has an unsafe path.")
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
