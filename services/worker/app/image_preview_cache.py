"""Disposable display buffers within the existing bounded preview cache."""
import gzip
import hashlib
import json
from pathlib import Path
import tempfile

from .storage import require_space

VERSION = 2  # BANZAI previews must have passed the required BPM structure check.
MAX_BYTES = 8 * 1024**2


def preview_cache_path(root: Path, source: Path, calibrated: bool, max_size: int) -> Path:
    stat = source.stat()
    identity = [VERSION, str(source.resolve()), stat.st_dev, stat.st_ino,
                stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, calibrated, max_size]
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return root / "display" / f"{key}.json.gz"


def read_preview(path: Path):
    try:
        with gzip.open(path, "rb") as stream:
            data = stream.read(MAX_BYTES + 1)
        if len(data) <= MAX_BYTES:
            payload = json.loads(data)
            if (isinstance(payload, dict) and payload.get("resolution") == "preview"
                    and all(key in payload for key in ("width", "height", "pixels", "histogram", "auto_limits", "fits_header"))
                    and isinstance(payload["pixels"], dict) and isinstance(payload["pixels"].get("data"), str)):
                return payload
    except (OSError, ValueError, EOFError):
        pass
    return None


def save_preview(path: Path, payload: dict | str):
    """Cache failure or low storage never prevents review or screening."""
    temporary = None
    try:
        data = json.dumps(payload, allow_nan=False).encode()
        if len(data) > MAX_BYTES:
            return
        require_space(path.parent.parent.parent, len(data) * 2)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            with gzip.GzipFile(fileobj=stream, mode="wb", compresslevel=1, mtime=0) as zipped:
                zipped.write(data)
        temporary.replace(path)
    except (OSError, ValueError):
        pass
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
