"""Atomic, resumable storage of public Roman products by revision and SHA-256."""

from __future__ import annotations

import base64
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import time
from typing import TYPE_CHECKING

from . import mast_http
from .mast_http import ArchiveError, Cancel, Progress, Retryable, RevisionChanged

if TYPE_CHECKING:
    from .archive import Product

_CHUNK = 1024**2
_CHECKPOINT = 16 * _CHUNK
_SHA256 = re.compile(r"[a-f0-9]{64}")


def _etag(value) -> str | None:
    # Resume only with a strong validator. ETags are opaque, not MD5 checksums.
    if isinstance(value, str) and re.fullmatch(r'"[A-Za-z0-9._:-]{1,200}"', value):
        return value
    return None


def _metadata(path: Path) -> dict:
    try:
        if path.stat().st_size > 64 * 1024:
            return {}
        data = json.loads(path.read_bytes())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError, RecursionError):
        return {}


def _save(path: Path, record: dict) -> None:
    # Called only while holding the per-revision lock.
    temp = path.with_suffix(".tmp")
    temp.write_text(
        json.dumps(record, allow_nan=False, sort_keys=True), encoding="utf-8"
    )
    os.replace(temp, path)


def _receipt_path(path: Path) -> Path:
    return path.with_name(path.name + ".json")


def download_receipt(path: Path) -> dict:
    """Return local byte identity and the exact MAST metadata for a completed file."""
    path = Path(path)
    info = _metadata(_receipt_path(path))
    if (
        info.get("filename") != path.name
        or info.get("sha256") != path.parent.name
        or info.get("revision") != path.parent.parent.name
        or not path.is_file()
        or info.get("size") != path.stat().st_size
    ):
        raise ArchiveError("Missing or inconsistent Roman download receipt.")
    return info


def _digest(path: Path, cancel: Cancel, size: int):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while size > 0:
            if cancel:
                cancel()
            chunk = stream.read(min(size, _CHUNK))
            if not chunk:
                raise ArchiveError("Roman product changed during verification.")
            digest.update(chunk)
            size -= len(chunk)
    return digest


def _cached(
    root: Path,
    product: Product,
    cancel: Cancel,
    expected_sha256: str | None,
) -> tuple[Path | None, dict]:
    digest = expected_sha256 or _metadata(root / "current.json").get("sha256")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        return None, {}
    path = root / digest / product.filename
    try:
        receipt = download_receipt(path)
    except ArchiveError:
        return None, {}
    if (
        receipt.get("size") != product.size
        or receipt.get("product") != product.to_dict()
        or _digest(path, cancel, product.size).hexdigest() != digest
    ):
        return None, {}
    return path, receipt


def _prefix(partial: Path, checkpoint: Path, size: int, cancel: Cancel) -> tuple:
    info = _metadata(checkpoint)
    offset, etag = info.get("bytes"), _etag(info.get("etag"))
    if (
        etag
        and type(offset) is int
        and 0 < offset < size
        and partial.is_file()
        and partial.stat().st_size >= offset
    ):
        digest = _digest(partial, cancel, offset)
        if digest.hexdigest() == info.get("sha256"):
            with partial.open("r+b") as stream:
                stream.truncate(offset)
            return offset, digest, etag
    partial.unlink(missing_ok=True)
    checkpoint.unlink(missing_ok=True)
    return 0, hashlib.sha256(), None


def _valid_format(path: Path, kind: str) -> bool:
    with path.open("rb") as stream:
        if kind == "image":
            return (
                re.fullmatch(
                    rb"#ASDF [0-9]+(?:\.[0-9]+){1,2}\r?\n", stream.readline(64)
                )
                is not None
            )
        size = path.stat().st_size
        if stream.read(4) != b"PAR1" or size < 12:
            return False
        stream.seek(-8, os.SEEK_END)
        metadata_size = int.from_bytes(stream.read(4), "little")
        return 0 < metadata_size <= size - 12 and stream.read(4) == b"PAR1"


def _fetch(
    client,
    root: Path,
    product: Product,
    previous: Path | None,
    receipt: dict,
    cancel: Cancel,
    progress: Progress,
    expected_sha256: str | None,
) -> Path:
    partial = root / "data.part"
    checkpoint = root / "resume.json"
    offset, digest, validator = _prefix(partial, checkpoint, product.size, cancel)
    headers = {}
    if offset:
        headers.update({"Range": f"bytes={offset}-", "If-Range": validator})
    elif previous and (tag := _etag(receipt.get("etag"))):
        headers["If-None-Match"] = tag
    if progress:
        action = f"Resuming at byte {offset}" if offset else "Retrieving"
        progress(f"{action} {product.filename} ({product.size} bytes).")
    level = "L2" if product.kind == "image" else "L4"
    key = f"/roman/public/{product.program}/{level}/{product.filename}"
    with mast_http.open_product(client, product.filename, key, headers) as response:
        status = response.status_code
        etag = _etag(response.headers.get("ETag"))
        last_modified = response.headers.get("Last-Modified")
        if status == 304:
            if (
                previous
                and "If-None-Match" in headers
                and (etag is None or headers["If-None-Match"] == etag)
            ):
                return previous
            raise ArchiveError("MAST returned an unexpected cache validation response.")
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ArchiveError("Unexpected content encoding for Roman product.")
        if status in (206, 416):
            byte_range = response.headers.get("Content-Range", "")
            match = re.fullmatch(
                r"bytes (?:[0-9]+-[0-9]+|\*)/([0-9]{1,20})", byte_range
            )
            if match and int(match[1]) != product.size:
                raise RevisionChanged(
                    "Roman product range size changed. Repeat discovery."
                )
        if status == 416 or (status == 206 and (not offset or etag != validator)):
            checkpoint.unlink(missing_ok=True)
            raise Retryable("Roman product changed while resuming")
        if status == 206:
            expected = f"bytes {offset}-{product.size - 1}/{product.size}"
            if response.headers.get("Content-Range") != expected:
                checkpoint.unlink(missing_ok=True)
                raise Retryable("Invalid MAST byte range")
        else:
            # Full response when the remote object changed or does not support ranges.
            offset, digest = 0, hashlib.sha256()
            checkpoint.unlink(missing_ok=True)
            partial.unlink(missing_ok=True)
        length = response.headers.get("Content-Length")
        if length is not None:
            if not re.fullmatch(r"[0-9]{1,20}", length):
                raise ArchiveError("Invalid Roman product content length.")
            if int(length) != product.size - offset:
                raise RevisionChanged("Roman product size changed. Repeat discovery.")
        if shutil.disk_usage(root).free < product.size - offset:
            raise ArchiveError("Insufficient free space for Roman product.")
        written = offset
        reported = offset
        with partial.open("ab" if offset else "wb") as stream:
            try:
                for chunk in response.iter_content(_CHUNK):
                    if cancel:
                        cancel()
                    if written + len(chunk) > product.size:
                        raise RevisionChanged(
                            "Roman product exceeded its advertised size."
                        )
                    stream.write(chunk)
                    digest.update(chunk)
                    written += len(chunk)
                    if written - reported >= _CHECKPOINT:
                        if progress:
                            progress(
                                f"{product.filename} received {written} of {product.size} bytes."
                            )
                        if etag and written < product.size:
                            stream.flush()
                            _save(
                                checkpoint,
                                {
                                    "bytes": written,
                                    "sha256": digest.hexdigest(),
                                    "etag": etag,
                                },
                            )
                        reported = written
            finally:
                if etag and 0 < written < product.size:
                    stream.flush()
                    _save(
                        checkpoint,
                        {"bytes": written, "sha256": digest.hexdigest(), "etag": etag},
                    )
            stream.flush()
            os.fsync(stream.fileno())
        if written != product.size:
            raise Retryable("Incomplete Roman download")
        expected_sha = response.headers.get("x-amz-checksum-sha256")
        if (
            expected_sha
            and status == 200
            and not re.fullmatch(r"[A-Za-z0-9+/]{43}=-[0-9]+", expected_sha)
            and base64.b64encode(digest.digest()).decode() != expected_sha
        ):
            checkpoint.unlink(missing_ok=True)
            partial.unlink(missing_ok=True)
            raise ArchiveError("Roman product checksum mismatch.")
    if not _valid_format(partial, product.kind):
        checkpoint.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)
        raise ArchiveError("Unexpected Roman product format.")
    if cancel:
        cancel()
    checksum = digest.hexdigest()
    if expected_sha256 and checksum != expected_sha256:
        raise RevisionChanged(
            f"SHA-256 differs from the frozen revision of {product.filename}."
        )
    path = root / checksum / product.filename
    path.parent.mkdir(exist_ok=True)
    os.replace(partial, path)
    _save(
        _receipt_path(path),
        {
            "filename": product.filename,
            "uri": product.uri,
            "revision": product.revision,
            "sha256": checksum,
            "size": product.size,
            "product": product.to_dict(),
            "etag": etag,
            "last_modified": last_modified,
            "retrieved_utc": dt.datetime.now(dt.UTC).isoformat(),
        },
    )
    _save(root / "current.json", {"sha256": checksum})
    checkpoint.unlink(missing_ok=True)
    return path


def download(
    product: Product,
    cache_dir: Path,
    *,
    max_bytes: int = 512 * 1024**2,
    cancel: Cancel = None,
    progress: Progress = None,
    refresh: bool = False,
    offline: bool = False,
    expected_sha256: str | None = None,
    attempts: int = 4,
) -> Path:
    """Fetch one MAST detector product. A cache hit always verifies local SHA-256.

    Set refresh=True to revalidate an unchanged metadata revision against
    MAST. When the bytes change, old content-addressed paths remain valid.
    An expected SHA-256 selects that version, even when it is no longer current.
    Offline replay requires an intact local product and never opens a session.
    Set attempts=1 for campaigns with a single-transfer payload budget.
    """
    from .archive import Product

    if not isinstance(product, Product):
        raise ValueError("Expected a discovered Roman product.")
    if type(attempts) is not int or not 1 <= attempts <= 4:
        raise ValueError("Choose one to four transfer attempts.")
    if type(max_bytes) is not int or max_bytes <= 0 or product.size > max_bytes:
        raise ValueError("Roman product exceeds the configured download byte limit.")
    if type(offline) is not bool or type(refresh) is not bool or (offline and refresh):
        raise ValueError("Use either offline replay or online revalidation.")
    if expected_sha256 is not None and (
        not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256)
    ):
        raise ValueError("Expected a lowercase SHA-256 digest.")
    if cancel:
        cancel()
    root = Path(cache_dir) / product.revision
    if offline:
        previous, _ = _cached(root, product, cancel, expected_sha256)
        if not previous:
            raise ArchiveError(
                f"Required offline product {product.filename} is absent or invalid."
            )
        if progress:
            progress(f"Verified offline {product.filename}.")
        return previous
    root.mkdir(parents=True, exist_ok=True)
    with (root / "download.lock").open("a+b") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if cancel:
                    cancel()
                time.sleep(0.2)
        previous, receipt = _cached(root, product, cancel, expected_sha256)
        if previous and not refresh:
            if progress:
                progress(f"Verified cached {product.filename}.")
            return previous
        with mast_http.session() as client:
            try:
                return mast_http.retry(
                    lambda: _fetch(
                        client,
                        root,
                        product,
                        previous,
                        receipt,
                        cancel,
                        progress,
                        expected_sha256,
                    ),
                    cancel=cancel,
                    progress=progress,
                    attempts=attempts,
                )
            except RevisionChanged:
                # A stale resumable prefix must not survive into a refreshed run.
                # Never remove a completed, content-addressed product.
                (root / "resume.json").unlink(missing_ok=True)
                (root / "data.part").unlink(missing_ok=True)
                raise
