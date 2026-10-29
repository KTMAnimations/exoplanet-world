"""Keep verified originals across retries; publish only a complete archive dataset."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from threading import Lock

from .storage import require_space
from .file_integrity_receipts import VerifiedInputs, identity


def regular_file(path, label="LCO"):
    if path.is_symlink() or path.exists() and not path.is_file():
        raise ValueError(f"Invalid saved {label} download. Start a new import.")


class DownloadCache:
    def __init__(self, root: Path, manifest: dict, *, provider="lco"):
        if provider not in {"lco", "liverpool"}:
            raise ValueError("Unsupported archive provider")
        self.provider = provider
        label = self.label = "LCO" if provider == "lco" else "Liverpool"
        identity = manifest["id"]
        if not re.fullmatch(r"[a-f0-9]{64}", identity):
            raise ValueError("Invalid archive sequence identity.")
        self.root = root
        self.staging = root / (f".{provider}-downloading-" + identity)
        self.science = self.staging / "science"
        self.checksums = root / (f".{provider}-checksums-" + identity)
        self.names = {frame["filename"] for frame in manifest["files"]}
        if len(self.names) != len(manifest["files"]):
            raise ValueError("This archive sequence contains duplicate filenames.")
        self.verified = {}
        self.lock = Lock()
        pattern = r"[a-z0-9]+-[a-z0-9]+-\d{8}-\d+-e91\.fits\.fz" if provider == "lco" else r"[qh]_e_\d{8}_\d+_\d+_\d+_1\.fits(?:\.gz)?"
        if any(not re.fullmatch(pattern, name, re.I) for name in self.names):
            raise ValueError("Invalid archive frame filename.")
        for path in (self.staging, self.science, self.checksums):
            if path.is_symlink() or path.exists() and not path.is_dir():
                raise ValueError(f"Invalid saved {label} download. Start a new import.")
            path.mkdir(exist_ok=True)
        if any(path.name not in {"science", f"{provider}-provenance.json"} for path in self.staging.iterdir()):
            raise ValueError("Saved archive downloads contain unexpected files.")
        self.written_bytes = 0
        for path in self.science.iterdir():
            regular_file(path, self.label)
            if path.name not in self.names:
                raise ValueError("Saved archive downloads differ from the selected sequence.")
            self.written_bytes += path.stat().st_size

    def paths(self, frame):
        name = frame["filename"]
        if name not in self.names:
            raise ValueError("Unexpected archive frame.")
        image, checksum = self.science / name, self.checksums / (name + ".sha256")
        regular_file(image, self.label)
        regular_file(checksum, self.label)
        return image, checksum

    def read_verified(self, frame, limit):
        """Return immutable bytes with the digest verified during this read.

        The sidecar alone is never trusted: every saved read still hashes all
        bytes and checks the open file's identity before and after reading.
        Keeping the verified pair together avoids hashing those bytes twice.
        """
        image, checksum = self.paths(frame)
        if (not image.is_file() or not checksum.is_file() or image.stat().st_size > limit
                or checksum.stat().st_size != 64):
            return None
        try:
            expected = checksum.read_text(encoding="ascii")
        except UnicodeError:
            return None
        with image.open('rb') as source:
            before = identity(os.fstat(source.fileno()))
            data = source.read()
            after = identity(os.fstat(source.fileno()))
        if before != after or hashlib.sha256(data).hexdigest() != expected:
            return None
        with self.lock:
            self.verified[frame['filename']] = (after, expected)
        return data, expected

    def write(self, frame, data, digest):
        image, checksum = self.paths(frame)
        require_space(self.root, len(data))
        previous = image.stat().st_size if image.exists() else 0
        temporary = self.checksums / (frame["filename"] + ".part")
        regular_file(temporary, self.label)
        # The importer computed this digest from these exact downloaded bytes.
        # Retain the descriptor through publication so its receipt identifies
        # the completed private write, including the rename's change time.
        with temporary.open('wb') as output:
            output.write(data)
            output.flush()
            temporary.replace(image)
            info = os.fstat(output.fileno())
            if info.st_size != len(data):
                raise OSError('The complete archive image could not be written')
            with self.lock:
                self.verified[frame['filename']] = (identity(info), digest)
        temporary.write_text(digest, encoding="ascii")
        temporary.replace(checksum)
        self.written_bytes += len(data) - previous

    def publish(self, manifest):
        if {path.name for path in self.science.iterdir()} != self.names:
            raise ValueError("The complete archive sequence has not been downloaded.")
        metadata = self.staging / f"{self.provider}-provenance.json"
        temporary = self.checksums / "manifest.part"
        regular_file(metadata, self.label)
        regular_file(temporary, self.label)
        temporary.write_text(json.dumps(manifest, indent=2))
        temporary.replace(metadata)
        self.staging.replace(self.root / "dataset")
        receipts = VerifiedInputs(self.root)
        for name, (verified_identity, checksum) in self.verified.items():
            image = self.root / 'dataset' / 'science' / name
            # A changed file gets no receipt and must undergo ordinary full
            # verification. Renaming the parent directory preserves file data.
            if not image.is_symlink() and identity(image.stat()) == verified_identity:
                receipts.remember(verified_identity, checksum)
        receipts.flush()
        shutil.rmtree(self.checksums)
