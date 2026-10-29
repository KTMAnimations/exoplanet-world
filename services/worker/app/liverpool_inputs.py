"""Verify native Liverpool originals without copying or re-calibrating them."""
from .executions import check_cancelled
from .file_integrity_receipts import VerifiedInputs


def native_dataset(dataset):
    return (dataset.name == "dataset" and not dataset.is_symlink()
            and (dataset.parent / "liverpool-source.json").is_file()
            and (dataset / "liverpool-provenance.json").is_file())


def directory_members(archive, dataset, cancelled=None, *, progress=None):
    if archive != dataset / "liverpool-provenance.json" or not native_dataset(dataset):
        return False
    from .browser_lco_inputs import directory_source
    descriptor = directory_source(dataset.parent, provider="liverpool")
    receipts = VerifiedInputs(dataset.parent)
    for index, frame in enumerate(descriptor["files"]):
        check_cancelled(cancelled)
        with (dataset / frame["path"]).open("rb") as source:
            if receipts.digest(source) != frame["sha256"]:
                raise ValueError("A Liverpool frame failed its integrity check. Reimport the sequence.")
        if progress:
            progress(index + 1, len(descriptor["files"]))
    receipts.flush()
    return True
