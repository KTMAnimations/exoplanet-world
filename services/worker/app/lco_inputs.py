"""read verified originals through placeholder images"""
from contextlib import contextmanager
import gzip
import io
import json
import os
from pathlib import Path
import re
import zlib

from astropy.io import fits
from astropy.utils.decorators import lazyproperty
import numpy as np

try:
    from .archive_providers import filename_pattern
    from .lco_pixels import banzai_pixels
    from .liverpool_metadata import validate_header
    from .file_integrity import file_sha256
except ImportError:  #runs as child script beside exotic
    from archive_providers import filename_pattern
    from lco_pixels import banzai_pixels
    from liverpool_metadata import validate_header
    from file_integrity import file_sha256


MAX_LIVERPOOL_FRAME_BYTES = 96 * 1024**2


def _inflate_single(file):
    #gzip wrapper checks header and trailer
    decoder = zlib.decompressobj(zlib.MAX_WBITS + 16)
    decoded = io.BytesIO()
    while chunk := file.read(512 * 1024):
        while chunk:
            amount = min(4 * 1024**2, MAX_LIVERPOOL_FRAME_BYTES + 1 - decoded.tell())
            pixels = decoder.decompress(chunk, amount)
            if decoded.tell() + len(pixels) > MAX_LIVERPOOL_FRAME_BYTES:
                raise ValueError("Liverpool image exceeds the supported size.")
            decoded.write(pixels)
            if decoder.eof:
                #preserve multiple members and zero padding
                if decoder.unused_data or file.read(1):
                    return None
                decoded.seek(0)
                return decoded
            chunk = decoder.unconsumed_tail
    return None


def inflate_liverpool(file):
    if getattr(file, "seekable", lambda: False)():
        start = file.tell()
        try:
            decoded = _inflate_single(file)
            if decoded is not None:
                return decoded
        except zlib.error:
            pass
        #keep standard gzip error behavior
        file.seek(start)
    #inflate once within the archive limit
    decoded = io.BytesIO()
    with gzip.GzipFile(fileobj=file) as source:
        while chunk := source.read(4 * 1024**2):
            if decoded.tell() + len(chunk) > MAX_LIVERPOOL_FRAME_BYTES:
                raise ValueError("Liverpool image exceeds the supported size.")
            decoded.write(chunk)
    decoded.seek(0)
    return decoded


def _liverpool_pixels(file, header, open_fits):
    source = inflate_liverpool(file) if str(file.name).endswith(".gz") else file
    with open_fits(source, memmap=False) as hdus:
        if len(hdus) != 1 or hdus[0].header.get("NAXIS") != 2:
            raise ValueError("Expected one calibrated Liverpool image.")
        validate_header(hdus[0].header)
        if hdus[0].shape != (header["NAXIS2"], header["NAXIS1"]):
            raise ValueError("The Liverpool frame dimensions changed. Reimport the sequence.")
        #match staged double precision fits order
        return np.asarray(hdus[0].data, dtype=">f8")


class _LcoImage(fits.PrimaryHDU):
    @lazyproperty
    def data(self):
        #match astropy hdus without decoding pixels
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
        if item.get("provider", "lco") not in ("lco", "liverpool"):
            raise ValueError("Invalid archive reduction source")
        if item.get("provider") == "liverpool":
            if relative.parent != Path("dataset/science") or not filename_pattern("liverpool").fullmatch(source.name):
                raise ValueError("Invalid Liverpool reduction source")
        #keep canonical headers serialized until requested
        header = item.get("header")
        if not isinstance(header, str) or not header.isascii() or not header.startswith("SIMPLE  =") or len(header) % 2880:
            raise ValueError("Invalid archive reduction header")
        inputs[str(staged / name)] = {**item, "source": source}
    original_open, original_data, original_header = fits.open, fits.getdata, fits.getheader
    verified = {}

    def lookup(name):
        if not isinstance(name, (str, bytes, os.PathLike)):
            return None
        return inputs.get(str(Path(os.fsdecode(name)).resolve()))

    @contextmanager
    def checked_source(item):
        source = item["source"]
        label = "Liverpool" if item.get("provider") == "liverpool" else "LCO"
        try:
            with source.open("rb") as file:
                stat = os.fstat(file.fileno())
                identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                if stat.st_size != item["bytes"]:
                    raise ValueError(f"An original {label} frame changed. Reimport the sequence.")
                if verified.get(source) != identity:
                    if file_sha256(file) != item["sha256"]:
                        raise ValueError(f"An original {label} frame failed its integrity check.")
                    verified[source] = identity
                    file.seek(0)
                yield file
        except OSError as exc:
            #exotic would silently skip oserror files
            raise ValueError(f"An original {label} frame could not be read. Retry this observation.") from exc

    def staged_header(item):
        return fits.Header.fromstring(item["header"])

    def load(item, header):
        with checked_source(item) as file:
            if item.get("provider") == "liverpool":
                return _liverpool_pixels(file, header if header is not None else staged_header(item), original_open)
            with original_open(file, memmap=False) as hdus:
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
        #verify original even on bare open
        with checked_source(item):
            pass
        image = _LcoImage.fromstring(item["header"].encode("ascii"))
        header = image.header
        image._load_pixels = lambda: load(item, header)
        return fits.HDUList([image])

    def get_data(filename, *args, **kwargs):
        item = lookup(filename)
        if item is None:
            return original_data(filename, *args, **kwargs)
        extension(args, kwargs)
        header = staged_header(item) if kwargs.get("header") else None
        data = load(item, header)
        return (data, header) if kwargs.get("header") else data

    def get_header(filename, *args, **kwargs):
        item = lookup(filename)
        if item is None:
            return original_header(filename, *args, **kwargs)
        extension(args, kwargs)
        return staged_header(item)

    fits.open, fits.getdata, fits.getheader = open_input, get_data, get_header
    try:
        yield
    finally:
        fits.open, fits.getdata, fits.getheader = original_open, original_data, original_header
