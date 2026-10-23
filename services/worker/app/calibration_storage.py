"""Disk storage for calibration groups; CCDProc still performs every average."""
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import tempfile


@dataclass(frozen=True)
class CalibrationImage:
    path: str
    metadata: object
    wcs: object
    unit: object


class CalibrationImages:
    """Retain one processed image at a time instead of a sequence of arrays.

    FITS stores the original floating values, masks and uncertainties losslessly.
    The same CCDProc combine routine, image order and memory budget are used on
    both hosts. Its file-input path loads only one image for each tile at a time.
    """
    def __init__(self, root):
        directory = Path(root) / 'calibration-input'
        directory.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix='.masters-', dir=directory)
        self.count = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.directory.cleanup()

    def save(self, image):
        if isinstance(image, CalibrationImage):
            return image
        file = Path(self.directory.name) / f'{self.count:06d}.fits'
        self.count += 1
        image.write(file)
        return CalibrationImage(str(file), deepcopy(image.meta), deepcopy(image.wcs), image.unit)

    def average(self, images):
        import ccdproc
        references = [self.save(image) for image in images]
        result = ccdproc.combine([image.path for image in references], method='average', mem_limit=128 * 1024**2, memmap=False)
        # Serialization adds structural FITS keywords. Keep the same CCDProc
        # metadata as its original CCDData-input path, including operation logs.
        result.meta = deepcopy(references[0].metadata)
        result.wcs = deepcopy(references[0].wcs)
        result.unit = references[0].unit
        return result
