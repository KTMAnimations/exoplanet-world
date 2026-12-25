"""disk storage for calibration groups"""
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
    """retain one processed image at a time"""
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
        #keep ccdproc metadata after serialization
        result.meta = deepcopy(references[0].metadata)
        result.wcs = deepcopy(references[0].wcs)
        result.unit = references[0].unit
        return result
