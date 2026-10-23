"""Exact SHA-256 on the open input, with an optional native host byte reader.

Node hashes its own disk descriptor without copying gigabytes through the
WebAssembly heap. It can reuse a verified digest while the native file identity
and nanosecond change timestamps remain unchanged, including private server
checkpoints retained across retries.
Browser and in-memory files use Python's identical SHA-256 implementation.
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
