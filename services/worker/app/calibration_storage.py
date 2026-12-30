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
        if isinstance(images, list) and len(images) == 1 and not isinstance(images[0], CalibrationImage):
            return process_strips(lambda image: ccdproc.Combiner([image]).average_combine(),
                                  images[0], average=True)
        references = [self.save(image) for image in images]
        result = ccdproc.combine([image.path for image in references], method='average', mem_limit=128 * 1024**2, memmap=False)
        #keep ccdproc metadata after serialization
        result.meta = deepcopy(references[0].metadata)
        result.wcs = deepcopy(references[0].wcs)
        result.unit = references[0].unit
        return result


STRIP_THRESHOLD = 4_000_000
STRIP_ROWS = 128


def process_strips(operation, *images, average=False, **options):
    """bound temporary ccdproc arrays by row count"""
    import numpy as np
    from astropy.nddata import CCDData, StdDevUncertainty
    first = images[0]
    if first.data.size < STRIP_THRESHOLD and not average:
        return operation(*images, **options)
    shape = first.shape
    data = np.empty(shape, dtype=np.float64)
    mask = uncertainty = None
    for start in range(0, shape[0], STRIP_ROWS):
        rows = slice(start, start + STRIP_ROWS)
        part = operation(*(image[rows] for image in images), **options)
        if start == 0:
            if part.mask is not None:
                mask = np.empty(shape, dtype=bool)
            if part.uncertainty is not None:
                uncertainty = np.empty_like(data)
        data[rows] = part.data
        if mask is not None:
            mask[rows] = part.mask
        if uncertainty is not None:
            uncertainty[rows] = part.uncertainty.array
    return CCDData(data, mask=mask, unit=part.unit, wcs=deepcopy(first.wcs),
                   meta=deepcopy(first.meta if average else part.meta),
                   uncertainty=StdDevUncertainty(uncertainty, copy=False) if uncertainty is not None else None)
