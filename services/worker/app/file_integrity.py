"""Exact SHA-256 on the open input, with an optional native host byte reader.

Node hashes its own disk descriptor without copying gigabytes through the
WebAssembly heap. It can reuse a verified digest while the native file identity
and nanosecond change timestamps remain unchanged, including private server
checkpoints retained across retries.
Browser and in-memory files use Python's identical SHA-256 implementation.
An original frame the browser already hashed while saving it, and found equal to
the server's manifest, returns that digest instead of being read again.
"""
import hashlib
import os
import re

host_sha256 = None

# Original frames the browser hashed as it wrote them, each equal to the server's
# manifest: real path -> (bytes, sha256). Filled when it mounts those frames.
browser_verified: dict[str, tuple[int, str]] = {}


def add_browser_frames(frames):
    for path, (size, digest) in frames.items():
        if type(size) is int and size > 0 and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
            browser_verified[os.path.realpath(path)] = (size, digest)


def remember_browser_frames(frames):
    """Replace the browser-verified frames with ``{path: [bytes, sha256]}``."""
    browser_verified.clear()
    add_browser_frames(frames)


def _browser_digest(stream):
    name = getattr(stream, "name", None) if browser_verified else None
    known = browser_verified.get(os.path.realpath(name)) if isinstance(name, str) else None
    if known is None or stream.tell() != 0 or os.fstat(stream.fileno()).st_size != known[0]:
        return None
    stream.seek(0, 2)
    return known[1]


def file_sha256(stream):
    known = _browser_digest(stream)
    if known is not None:
        return known
    if host_sha256 is not None:
        digest = host_sha256(stream.fileno(), stream.tell())
        if digest is not None:
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("The host returned an invalid input checksum")
            stream.seek(0, 2)
            return digest
    return hashlib.file_digest(stream, "sha256").hexdigest()
