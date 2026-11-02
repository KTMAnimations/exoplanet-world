"""Reference catalogs and magnitudes from each retained DECam image's own calibration."""
import functools
import math

from ..rubin.storage import read_json

CATALOGS = {'Gaia-2': 'Gaia DR2', 'Gaia-3': 'Gaia DR3', 'PS1': 'Pan-STARRS1'}


@functools.lru_cache(maxsize=1024)
def image(stored, checksum):
    """Calibration cards of one image; the checksum keys the cache to exact bytes."""
    from astropy.io import fits
    try:
        with fits.open(stored) as hdus:
            header = next((h.header for h in hdus if 'MAGZERO' in h.header or 'ASTRMREF' in h.header), hdus[0].header)
            zero = float(header.get('MAGZERO', 'nan'))
            return {'astrometric_catalog': CATALOGS.get(str(header.get('ASTRMREF', '')), header.get('ASTRMREF')),
                    'photometric_catalog': CATALOGS.get(str(header.get('PHOTREF', '')), header.get('PHOTREF')),
                    'band': header.get('BAND'), 'zero_point': zero if math.isfinite(zero) else None,
                    'program': header.get('PROPID'), 'observer': header.get('OBSERVER') or header.get('PROPOSER')}
    except (OSError, ValueError, TypeError):
        return None


def sources(path, work):
    found = {}
    for slot, item in enumerate(work['files']):
        if item['kind'] != 'image': continue
        record = read_json(path/'device'/work['id']/f'file-{slot}.json') if work.get('lazy_sources') else item
        if record and (path/record['stored_path']).is_file():
            found[work['rows'][item['row']]['obs_id']] = (str(path/record['stored_path']), record['stored_sha256'])
    return found


def calibrate(path, work, track):
    """Add aperture magnitudes on each exposure's zero point, without saving them."""
    files = sources(path, work); observations = []; cards = []
    for obs in track['observations']:
        card = image(*files[obs['exposure']]) if obs['exposure'] in files else None
        flux, snr = obs.get('flux'), obs.get('snr')
        measured = bool(card and card['zero_point'] is not None and isinstance(flux, (int, float)) and flux > 0)
        # CP images are in ADU and MAGZERO applies to the whole exposure.
        observations.append({**obs, 'mag': card['zero_point'] - 2.5*math.log10(flux) if measured else None,
                             'mag_uncertainty': 2.5/math.log(10)/snr if measured and isinstance(snr, (int, float)) and snr > 0 else None,
                             'band': card['band'] if card else None})
        if card: cards.append(card)
    values = lambda key: sorted({str(c[key]) for c in cards if c[key]}) or None
    return {**track, 'observations': observations,
            'calibration': {'astrometric_catalog': values('astrometric_catalog'), 'photometric_catalog': values('photometric_catalog'),
                            'bands': values('band'), 'programs': values('program'), 'observers': values('observer'), 'images': len(cards)}}
