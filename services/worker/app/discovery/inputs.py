"""Shared native/browser decoding with explicit supplemental coverage failures."""
from . import archive, science


def prepare_curves(paths, products, target, reference_sectors, progress=lambda *_: None):
    """Keep requested reference data mandatory; preserve usable extra sectors.

    Only the existing insufficient-cadence quality check can omit an additional
    observation. Identity, time-system, download and other failures still raise.
    The original light-curve decoder and every retained measurement are unchanged.
    """
    if len(paths) != len(products):
        raise archive.ArchiveError('The downloaded products do not match the requested observations.')
    sectors = {int(p['sequence_number']) for p in products}
    required = {int(s) for s in reference_sectors} or sectors
    if not required.issubset(sectors):
        raise archive.ArchiveError('A requested reference sector is missing from the input products.')
    curves, unavailable = [], []
    for offset, (product, path) in enumerate(zip(products, paths)):
        progress(offset, product)
        for attempt in range(2):
            try:
                curves.append(science.load_curve(path, product, target))
                break
            except (OSError, archive.ArchiveError) as error:
                if isinstance(error, archive.ArchiveError) and error.failure_kind == 'data_quality':
                    if int(product['sequence_number']) in required:
                        raise
                    unavailable.append({'sector': int(product['sequence_number']),
                                        'pipeline': product['provenance_name'], 'uri': product['dataURL'],
                                        'reason': str(error), 'failure_kind': error.failure_kind})
                    break
                if attempt:
                    raise
                path.unlink(missing_ok=True)
                path = archive.download_product(product)
    if not curves:
        raise archive.ArchiveError('No usable observations remain for this search.')
    return curves, unavailable
