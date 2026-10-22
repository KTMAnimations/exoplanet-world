"""Keep verified originals across retries; publish only a complete LCO dataset."""
import hashlib
import json
from pathlib import Path
import re
import shutil

from .storage import require_space


def regular_file(path):
    if path.is_symlink() or path.exists() and not path.is_file():
        raise ValueError("Invalid saved LCO download. Start a new import.")


class DownloadCache:
    def __init__(self, root: Path, manifest: dict):
        identity = manifest["id"]
        if not re.fullmatch(r"[a-f0-9]{64}", identity):
            raise ValueError("Invalid LCO sequence identity.")
        self.root = root
        self.staging = root / (".lco-downloading-" + identity)
        self.science = self.staging / "science"
        self.checksums = root / (".lco-checksums-" + identity)
        self.names = {frame["filename"] for frame in manifest["files"]}
        if any(not re.fullmatch(r"[a-z0-9]+-[a-z0-9]+-\d{8}-\d+-e91\.fits\.fz", name, re.I) for name in self.names):
            raise ValueError("Invalid LCO frame filename.")
        for path in (self.staging, self.science, self.checksums):
            if path.is_symlink() or path.exists() and not path.is_dir():
                raise ValueError("Invalid saved LCO download. Start a new import.")
            path.mkdir(exist_ok=True)
        if any(path.name not in {"science", "lco-provenance.json"} for path in self.staging.iterdir()):
            raise ValueError("Saved LCO downloads contain unexpected files.")
        self.written_bytes = 0
        for path in self.science.iterdir():
            regular_file(path)
            if path.name not in self.names:
                raise ValueError("Saved LCO downloads differ from the selected sequence.")
            self.written_bytes += path.stat().st_size

    def paths(self, frame):
        name = frame["filename"]
        if name not in self.names:
            raise ValueError("Unexpected LCO frame.")
        image, checksum = self.science / name, self.checksums / (name + ".sha256")
        regular_file(image)
        regular_file(checksum)
        return image, checksum

    def read(self, frame, limit):
        image, checksum = self.paths(frame)
        if (not image.is_file() or not checksum.is_file() or image.stat().st_size > limit
                or checksum.stat().st_size != 64):
            return None
        try:
            expected = checksum.read_text(encoding="ascii")
        except UnicodeError:
            return None
        data = image.read_bytes()
        return data if hashlib.sha256(data).hexdigest() == expected else None

    def write(self, frame, data, digest):
        image, checksum = self.paths(frame)
        require_space(self.root, len(data))
        previous = image.stat().st_size if image.exists() else 0
        temporary = self.checksums / (frame["filename"] + ".part")
        regular_file(temporary)
        temporary.write_bytes(data)
        temporary.replace(image)
        temporary.write_text(digest, encoding="ascii")
        temporary.replace(checksum)
        self.written_bytes += len(data) - previous

    def publish(self, manifest):
        if {path.name for path in self.science.iterdir()} != self.names:
            raise ValueError("The complete LCO sequence has not been downloaded.")
        metadata = self.staging / "lco-provenance.json"
        temporary = self.checksums / "manifest.part"
        regular_file(metadata)
        regular_file(temporary)
        temporary.write_text(json.dumps(manifest, indent=2))
        temporary.replace(metadata)
        self.staging.replace(self.root / "dataset")
        shutil.rmtree(self.checksums)
