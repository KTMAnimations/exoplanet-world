"""verify archive directory without copying"""
import hashlib
import json
import os

from .archive_providers import PROVIDERS, archive_dataset
from .executions import check_cancelled
from .file_integrity import browser_verified
from .file_integrity_receipts import VerifiedInputs, identity


def primary_receipt(files):
    """bind single image checks to ordered originals"""
    return hashlib.sha256("".join(frame["sha256"] for frame in files).encode("ascii")).hexdigest()


def directory_members(archive, dataset, cancelled=None, *, progress=None, verified_warnings=None, verified_primary=None):
    """true when dataset verified in place"""
    provider = archive_dataset(dataset)
    if provider is None or archive != dataset / PROVIDERS[provider]["provenance"]:
        return False
    from .browser_lco_inputs import directory_source
    descriptor = directory_source(dataset.parent, provider=provider)
    single_images = (provider == "liverpool" and verified_primary is not None and browser_verified
                     and json.loads(descriptor["provenance_json"]).get("gzip_primary_sha256") == primary_receipt(descriptor["files"]))
    receipts = VerifiedInputs(dataset.parent)
    total = len(descriptor["files"])
    if progress:
        progress(0, total)
    for index, frame in enumerate(descriptor["files"]):
        check_cancelled(cancelled)
        path = dataset / frame["path"]
        with path.open("rb") as source:
            if receipts.digest(source) != frame["sha256"]:
                raise ValueError(f"An original {PROVIDERS[provider]['label']} frame failed its integrity check. Reimport the sequence.")
            if single_images and browser_verified.get(str(path.resolve())) == (frame["bytes"], frame["sha256"]):
                verified_primary[frame["path"]] = (path, identity(os.fstat(source.fileno())), frame["sha256"])
        if progress and ((index + 1) % 20 == 0 or index + 1 == total):
            progress(index + 1, total)
    receipts.flush()
    if provider == "noirlab" and verified_warnings is not None and browser_verified:
        from .frame_checks import FRAME_CHECKS_VERSION
        #only reuse browser verified originals
        provenance = json.loads(descriptor["provenance_json"])
        if provenance.get("frame_checks_version") == FRAME_CHECKS_VERSION:
            for frame in provenance["files"]:
                if frame.get("role") != "science" or "warning" not in frame:
                    continue
                warning = frame["warning"]
                known = browser_verified.get(str((dataset / frame["path"]).resolve()))
                if known == (frame["bytes"], frame["sha256"]) and (
                        warning is None or isinstance(warning, str) and 0 < len(warning) <= 512):
                    verified_warnings[frame["path"]] = warning
    return True
