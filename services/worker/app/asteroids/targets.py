"""Known asteroids predicted inside a field, so reviewers can measure the poorly known ones.

Predictions come from the SkyBoT response the catalog check already cached;
motion is carried linearly across the field's exposures from its middle epoch.
"""
import json
import math
from pathlib import Path

import astropy.units as u
from astropy.coordinates import SkyCoord
from astropy.time import Time

from . import device, known
from .archive import ArchiveError
from .previews import measured_positions
from ..rubin.storage import digest

WORTH_MIN_ARCSEC, WORTH_MAX_ARCSEC = 5.0, 600.0  # an orbit worth improving, yet still findable in a 6′ field
FAINTEST_MAGNITUDE = 24.0
FIELD_ARCMIN = 6.0


def raw_catalog(ra, dec, mjd, directory):
    """SkyBoT rows with magnitude and rates, from the file known.cone caches."""
    params = {"RA": ra, "DEC": dec, "SR": .25, "TIME": mjd + 2400000.5, "-observer": "W84", "-filter": 0, "-objFilter": "111",
              "-refsys": "EQJ2000", "-mime": "json", "-output": "all", "-from": "ExoplanetWorld"}
    path = Path(directory) / (digest(params) + ".json")
    if not path.exists(): known.cone(ra, dec, mjd, directory)
    if not path.exists(): raise ArchiveError('The catalog cache layout changed; predictions are unavailable')
    try:
        rows = json.loads(path.read_bytes())
        if not isinstance(rows, list): raise ValueError()
        return rows
    except (ValueError, UnicodeDecodeError):
        raise ArchiveError('The catalog service gave no usable predictions for this field') from None


def _number(row, key):
    value = row.get(key)
    try: return float(value)
    except (TypeError, ValueError): return None


def _parse(row):
    coord = SkyCoord(row["RA (hms)"], row["DEC (dms)"], unit=(u.hourangle, u.deg), frame="icrs")
    return {'id': str(row.get('Num') or row['Name']), 'name': row['Name'], 'ra': float(coord.ra.deg), 'dec': float(coord.dec.deg),
            'uncertainty_arcsec': _number(row, 'Err (arcsec)'), 'magnitude': _number(row, 'VMag (mag)'),
            'rate_ra_arcsec_hour': _number(row, 'dRA (arcsec/h)'), 'rate_dec_arcsec_hour': _number(row, 'dDEC (arcsec/h)'), 'class': row.get('Class')}


def predicted(path, identity):
    work = device.packet(path, identity)
    rows = work['rows']
    epoch = lambda row: float(Time(row['date_obs'], scale='utc').mjd) + float(row['exptime']) / 172800
    middle = rows[len(rows) // 2]; t0 = epoch(middle)
    catalog = [_parse(r) for r in raw_catalog(work['search']['ra'], work['search']['dec'], t0, path / 'device' / identity / 'known')]
    center = SkyCoord(work['search']['ra'] * u.deg, work['search']['dec'] * u.deg)
    items = []
    for obj in catalog:
        if obj['magnitude'] is not None and obj['magnitude'] > FAINTEST_MAGNITUDE: continue
        positions = []
        for row in rows:
            hours = (epoch(row) - t0) * 24
            # SkyBoT's RA rate already includes cos(dec).
            ra = obj['ra'] + (obj['rate_ra_arcsec_hour'] or 0) * hours / 3600 / max(math.cos(math.radians(obj['dec'])), 1e-6)
            positions.append({'exposure': row['obs_id'], 'ra': ra % 360, 'dec': obj['dec'] + (obj['rate_dec_arcsec_hour'] or 0) * hours / 3600})
        uncertainty = obj['uncertainty_arcsec'] or 0
        nearest = min(center.separation(SkyCoord(p['ra'] * u.deg, p['dec'] * u.deg)).arcmin for p in positions)
        if nearest > FIELD_ARCMIN / 2 * math.sqrt(2) + uncertainty / 60: continue
        marks = measured_positions(work, positions)
        if not any(0 <= m['x'] <= 1 and 0 <= m['y'] <= 1 for m in marks): continue
        items.append({**obj, 'marks': marks, 'worth_measuring': WORTH_MIN_ARCSEC <= uncertainty <= WORTH_MAX_ARCSEC})
    items.sort(key=lambda i: (not i['worth_measuring'], -(i['uncertainty_arcsec'] or 0), i['name']))
    return {'items': items, 'epoch_exposure': middle['obs_id'], 'service': 'SkyBoT', 'observer': 'W84'}
