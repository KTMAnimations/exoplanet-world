"""Keep verified originals across retries; publish only a complete archive dataset."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from threading import Lock

from .archive_providers import ROLE_FOLDERS, download_pattern, frame_path, provider_spec, role_folders
from .storage import require_space
from .file_integrity_receipts import VerifiedInputs, identity


def regular_file(path, label="LCO"):
    if path.is_symlink() or path.exists() and not path.is_file():
        raise ValueError(f"Invalid saved {label} download. Start a new import.")


def checksum_name(relative):
    """The sidecar name of a frame's checksum. Science frames keep their original layout."""
    return relative.removeprefix(ROLE_FOLDERS["science"] + "/").replace("/", "~")


class DownloadCache:
    """Staged originals of one archive selection, keyed by dataset-relative path.

    Every manifest ``files`` entry has a ``filename`` and, for providers that
    carry calibrations, a ``role`` (science, bias, dark or flat). Each frame
    is stored at ``<role folder>/<filename>``; publication renames the staging
    folder to ``<job>/dataset``.
    """
    def __init__(self, root: Path, manifest: dict, *, provider="lco"):
        spec = provider_spec(provider)
        self.provider = provider
        label = self.label = spec["label"]
        identity = manifest["id"]
        if not re.fullmatch(r"[a-f0-9]{64}", identity):
            raise ValueError("Invalid archive sequence identity.")
        self.root = root
        self.staging = root / (f".{provider}-downloading-" + identity)
        self.science = self.staging / "science"
        self.checksums = root / (f".{provider}-checksums-" + identity)
        relative = [frame_path(provider, frame) for frame in manifest["files"]]
        self.names = set(relative)
        if len(self.names) != len(manifest["files"]):
            raise ValueError("This archive sequence contains duplicate filenames.")
        self.verified = {}
        self.lock = Lock()
        pattern = download_pattern(provider)
        if any(not isinstance(frame["filename"], str) or not pattern.fullmatch(frame["filename"]) for frame in manifest["files"]):
            raise ValueError("Invalid archive frame filename.")
        self.folders = role_folders(provider)
        used = [folder for folder in self.folders
                if folder == ROLE_FOLDERS["science"] or any(path.startswith(folder + "/") for path in self.names)]
        for path in (self.staging, *(self.staging / folder for folder in used), self.checksums):
            if path.is_symlink() or path.exists() and not path.is_dir():
                raise ValueError(f"Invalid saved {label} download. Start a new import.")
            path.mkdir(exist_ok=True)
        if any(path.name not in {*self.folders, spec["provenance"]} for path in self.staging.iterdir()):
            raise ValueError("Saved archive downloads contain unexpected files.")
        self.written_bytes = 0
        for relative, path in self._staged():
            regular_file(path, self.label)
            if relative not in self.names:
                raise ValueError("Saved archive downloads differ from the selected sequence.")
            self.written_bytes += path.stat().st_size

    def _staged(self):
        for folder in self.folders:
            directory = self.staging / folder
            if directory.is_symlink() or directory.exists() and not directory.is_dir():
                raise ValueError(f"Invalid saved {self.label} download. Start a new import.")
            if directory.is_dir():
                for path in directory.iterdir():
                    yield f"{folder}/{path.name}", path

    def paths(self, frame):
        relative = frame_path(self.provider, frame)
        if relative not in self.names:
            raise ValueError("Unexpected archive frame.")
        image, checksum = self.staging / relative, self.checksums / (checksum_name(relative) + ".sha256")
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
            self.verified[frame_path(self.provider, frame)] = (after, expected)
        return data, expected

    def write(self, frame, data, digest):
        image, checksum = self.paths(frame)
        relative = frame_path(self.provider, frame)
        require_space(self.root, len(data))
        previous = image.stat().st_size if image.exists() else 0
        temporary = self.checksums / (checksum_name(relative) + ".part")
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
                self.verified[relative] = (identity(info), digest)
        temporary.write_text(digest, encoding="ascii")
        temporary.replace(checksum)
        self.written_bytes += len(data) - previous

    def publish(self, manifest):
        if {relative for relative, _ in self._staged()} != self.names:
            raise ValueError("The complete archive sequence has not been downloaded.")
        metadata = self.staging / provider_spec(self.provider)["provenance"]
        temporary = self.checksums / "manifest.part"
        regular_file(metadata, self.label)
        regular_file(temporary, self.label)
        temporary.write_text(json.dumps(manifest, indent=2))
        temporary.replace(metadata)
        self.staging.replace(self.root / "dataset")
        receipts = VerifiedInputs(self.root)
        for relative, (verified_identity, checksum) in self.verified.items():
            image = self.root / 'dataset' / relative
            # A changed file gets no receipt and must undergo ordinary full
            # verification. Renaming the parent directory preserves file data.
            if not image.is_symlink() and identity(image.stat()) == verified_identity:
                receipts.remember(verified_identity, checksum)
        receipts.flush()
        shutil.rmtree(self.checksums)


ArchiveStore = DownloadCache
