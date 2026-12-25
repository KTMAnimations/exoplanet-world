"""exact sha256 with optional native reader"""
import hashlib
import os
import re

host_sha256 = None

#frames browser hashed while writing
browser_verified: dict[str, tuple[int, str]] = {}


def add_browser_frames(frames):
    for path, (size, digest) in frames.items():
        if type(size) is int and size > 0 and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
            browser_verified[os.path.realpath(path)] = (size, digest)


def remember_browser_frames(frames):
    """replace browser verified frames"""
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
