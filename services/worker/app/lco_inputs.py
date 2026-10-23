"""Read private LCO EXOTIC placeholders as exact masked images, one at a time.

Only the EXOTIC child installs this adapter. Other FITS files keep Astropy's
ordinary behavior. No scientific image array is retained between calls.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re

from astropy.io import fits
from astropy.utils.decorators import lazyproperty

try:
    from .lco_pixels import banzai_pixels
    from .file_integrity import file_sha256
except ImportError:  # Invoked alongside exotic_process.py as a child script.
    from lco_pixels import banzai_pixels
    from file_integrity import file_sha256


class _LcoImage(fits.PrimaryHDU):
    @lazyproperty
    def data(self):
        # Match ordinary Astropy HDUs: inspecting a header does not decode
        # pixels. The array belongs to this HDU, never to a sequence cache.
        return self._load_pixels()


@contextmanager
def native_lco_inputs(root):
    manifest = Path(root) / "science-input" / "lco-inputs.json" if root else None
    if manifest is None or not manifest.exists():
        yield
        return
    root = Path(root).resolve()
    staged = root / "science-input"
    if manifest.is_symlink() or manifest.stat().st_size > 256 * 1024**2:
        raise ValueError("Invalid LCO reduction inputs")
    payload = json.loads(manifest.read_text())
    if payload.get("version") != 1 or not isinstance(payload.get("files"), dict) or not 0 < len(payload["files"]) <= 10000:
        raise ValueError("Invalid LCO reduction inputs")
    inputs = {}
    for name, item in payload["files"].items():
        relative = Path(item["source"])
        source = root / relative
        if (not re.fullmatch(r"[0-9]{6}\.fits", name) or relative.is_absolute() or ".." in relative.parts
                or not relative.parts or relative.parts[0] != "dataset" or source.is_symlink()
                or not source.resolve().is_relative_to(root / "dataset")
                or not re.fullmatch(r"[a-f0-9]{64}", item["sha256"])):
            raise ValueError("Invalid LCO reduction source")
        inputs[str(staged / name)] = {**item, "source": source, "header": fits.Header.fromstring(item["header"])}
    original_open, original_data, original_header = fits.open, fits.getdata, fits.getheader
    verified = {}

    def lookup(name):
        if not isinstance(name, (str, bytes, os.PathLike)):
            return None
        return inputs.get(str(Path(os.fsdecode(name)).resolve()))

    @contextmanager
    def checked_source(item):
        source = item["source"]
        try:
            with source.open("rb") as file:
                stat = os.fstat(file.fileno())
                identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                if stat.st_size != item["bytes"]:
                    raise ValueError("An original LCO frame changed. Reimport the sequence.")
                if verified.get(source) != identity:
                    if file_sha256(file) != item["sha256"]:
                        raise ValueError("An original LCO frame failed its integrity check.")
                    verified[source] = identity
                    file.seek(0)
                yield file
        except OSError as exc:
            # EXOTIC's corruption check otherwise silently skips OSError files.
            raise ValueError("An original LCO frame could not be read. Retry this observation.") from exc

    def load(item):
        with checked_source(item) as file, original_open(file, memmap=False) as hdus:
            data, _, _, _ = banzai_pixels(hdus)
            return data

    def extension(args, kwargs):
        if args and args[0] not in (0, "SCI", ("SCI", 1)) or kwargs.get("ext", 0) not in (0, "SCI", ("SCI", 1)):
            raise ValueError("Unsupported LCO reduction image extension")

    def open_input(name=None, *args, **kwargs):
        item = lookup(name)
        if item is None:
            return original_open(name, *args, **kwargs)
        if (args and args[0] != "readonly") or kwargs.get("mode", "readonly") != "readonly":
            raise ValueError("LCO reduction inputs are read-only")
        # Verify the original even when EXOTIC only opens/closes the HDU in
        # corruption_check(). SCI/BPM decompression waits for .data; that read
        # verifies the source again in case it changed after this open.
        with checked_source(item):
            pass
        image = _LcoImage.fromstring(item["header"].tostring().encode("ascii"))
        image._load_pixels = lambda: load(item)
        return fits.HDUList([image])

    def get_data(filename, *args, **kwargs):
        item = lookup(filename)
        if item is None:
            return original_data(filename, *args, **kwargs)
        extension(args, kwargs)
        data = load(item)
        return (data, item["header"].copy()) if kwargs.get("header") else data

    def get_header(filename, *args, **kwargs):
        item = lookup(filename)
        if item is None:
            return original_header(filename, *args, **kwargs)
        extension(args, kwargs)
        return item["header"].copy()

    fits.open, fits.getdata, fits.getheader = open_input, get_data, get_header
    try:
        yield
    finally:
        fits.open, fits.getdata, fits.getheader = original_open, original_data, original_header
