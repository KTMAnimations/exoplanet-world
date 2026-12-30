"""verify archive directory without copying"""
import json

from .archive_providers import PROVIDERS, archive_dataset
from .executions import check_cancelled
from .file_integrity import browser_verified
from .file_integrity_receipts import VerifiedInputs


def directory_members(archive, dataset, cancelled=None, *, progress=None, verified_warnings=None):
    """true when dataset verified in place"""
    provider = archive_dataset(dataset)
    if provider is None or archive != dataset / PROVIDERS[provider]["provenance"]:
        return False
    from .browser_lco_inputs import directory_source
    descriptor = directory_source(dataset.parent, provider=provider)
    receipts = VerifiedInputs(dataset.parent)
    total = len(descriptor["files"])
    if progress:
        progress(0, total)
    for index, frame in enumerate(descriptor["files"]):
        check_cancelled(cancelled)
        with (dataset / frame["path"]).open("rb") as source:
            if receipts.digest(source) != frame["sha256"]:
                raise ValueError(f"An original {PROVIDERS[provider]['label']} frame failed its integrity check. Reimport the sequence.")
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
