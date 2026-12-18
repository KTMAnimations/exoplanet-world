"""Verify native Liverpool originals without copying or re-calibrating them."""
from .archive_providers import archive_dataset


def native_dataset(dataset):
    return archive_dataset(dataset) == "liverpool"


def directory_members(archive, dataset, cancelled=None, *, progress=None):
    if not native_dataset(dataset):
        return False
    from .archive_inputs import directory_members as verify
    return verify(archive, dataset, cancelled, progress=progress)
