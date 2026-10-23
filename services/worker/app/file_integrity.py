"""Exact SHA-256 on the open input, with an optional native host byte reader.

The shared science engine still checks every byte. Node can hash its own disk
file descriptor without copying gigabytes through the WebAssembly heap. Browser
files and in-memory files use Python's identical SHA-256 implementation.
"""
import hashlib
import re

host_sha256 = None


def file_sha256(stream):
    if host_sha256 is not None:
        digest = host_sha256(stream.fileno(), stream.tell())
        if digest is not None:
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("The host returned an invalid input checksum")
            stream.seek(0, 2)
            return digest
    return hashlib.file_digest(stream, "sha256").hexdigest()
