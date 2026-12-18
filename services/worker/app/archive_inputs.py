"""Verify any provider's published archive directory without copying it.

Every original, calibration frames included, must match the SHA-256 its
provenance recorded, and the directory must hold exactly those files.
"""
from .archive_providers import PROVIDERS, archive_dataset
from .executions import check_cancelled
from .file_integrity_receipts import VerifiedInputs


def directory_members(archive, dataset, cancelled=None, *, progress=None):
    """True after verifying ``dataset`` in place; False if ``archive`` is not its provenance."""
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
    return True
