"""Moving objects the Rubin pipeline left unlinked, from Data Preview catalogs.

Private to accounts with Rubin data rights. Only catalog rows and small image
cutouts are read, nothing is shared with other accounts, and Rubin's own
linkages (ssObjectId) are excluded so that only what its pipeline missed is
reviewed.
"""
import io
import math
import os
import re
from pathlib import Path

import requests

from . import identification, known
from .archive import ArchiveError, download
from .linker import Limits, associate
from ..rubin.storage import atomic_json, digest, file_hash, now, read_json

TAP = 'https://data.lsst.cloud/api/tap/sync'
DATALINK = 'https://data.lsst.cloud/api/datalink/links'
SKYBOT = 'https://ssp.imcce.fr/webservices/skybot/api/conesearch.php'
STATION = 'X05'
TAI_MINUS_UTC = 37.0  # seconds since 2017-01-01; Rubin times are TAI
LIMITS = Limits(max_rate=400, max_residual=.6, max_prediction_error=1.0, max_span_minutes=180)
RELIABILITY, MIN_SNR = .5, 5.0
TILE_RADIUS = .3  # degrees; a tile is the unit of review
GROUP_RADIUS, GROUP_HOURS, MIN_VISITS, MAX_ECLIPTIC_LATITUDE = .3, 2.0, 4, 15.0
SCHEMAS = ('dp1', 'dp2')  # DP1 (ComCam) has images on the IVOA services; DP2 catalogs are larger.
METHOD = 'rubin-diasource-v1'


def accounts():
    return {a.strip() for a in os.environ.get('EXOPLANET_WORLD_RUBIN_ACCOUNTS', '').split(',') if a.strip()}


def token():
    return os.environ.get('RSP_TOKEN', '')


def access(owner):
    return {'allowed': owner in accounts() and bool(token()), 'configured': bool(token())}


def require(owner):
    if not access(owner)['allowed']: raise ArchiveError('Rubin data is available only to accounts with Rubin data rights')


def _value(column, index):
    if getattr(column, 'mask', None) is not None and column.mask[index]: return None
    value = column[index]
    return value.item() if hasattr(value, 'item') else str(value)


def query(adql, maxrec=200000):
    """Rows as dicts. This service omits VOTable field names, so they come from the query."""
    from astropy.io.votable import parse_single_table
    try:
        response = requests.post(TAP, data={'LANG': 'ADQL', 'QUERY': adql, 'MAXREC': maxrec}, headers={'Authorization': 'Bearer ' + token()}, timeout=(20, 900))
    except requests.RequestException:
        raise ArchiveError('Rubin did not answer; retry later') from None
    if response.status_code != 200: raise ArchiveError(f'Rubin refused the query ({response.status_code})')
    error = re.search(r'QUERY_STATUS" value="ERROR">(.*?)</INFO>', response.text, re.S)
    if error: raise ArchiveError('Rubin rejected the query: ' + error.group(1).strip()[:120])
    table = parse_single_table(io.BytesIO(response.content)).to_table()
    names = [c.strip().split(' AS ')[-1].split('.')[-1].strip() for c in re.search(r'SELECT\s+(?:TOP\s+\d+\s+)?(.*?)\s+FROM', adql, re.S | re.I).group(1).split(',')]
    columns = list(table.columns.values())
    return [{name: _value(columns[i], row) for i, name in enumerate(names) if i < len(columns)} for row in range(len(table))]


def ecliptic_latitude(ra, dec):
    e, ra, dec = math.radians(23.439), math.radians(ra), math.radians(dec)
    return math.degrees(math.asin(math.sin(dec) * math.cos(e) - math.cos(dec) * math.sin(e) * math.sin(ra)))


def groups(visits, schema):
    """Pointings revisited at least four times within two hours on one night, near the ecliptic."""
    nights = {}
    for v in visits: nights.setdefault(math.floor(v['mjd_utc'] - .2), []).append(v)
    found = []
    for night, rows in nights.items():
        rows.sort(key=lambda v: v['mjd_utc']); used = set()
        for i, a in enumerate(rows):
            if i in used: continue
            members = [j for j, b in enumerate(rows) if j not in used and abs(b['mjd_utc'] - a['mjd_utc']) <= GROUP_HOURS / 24
                       and math.hypot((b['ra'] - a['ra']) * math.cos(math.radians(a['dec'])), b['dec'] - a['dec']) < GROUP_RADIUS]
            if len(members) < MIN_VISITS: continue
            used.update(members)
            ra = sum(rows[j]['ra'] for j in members) / len(members); dec = sum(rows[j]['dec'] for j in members) / len(members)
            latitude = ecliptic_latitude(ra, dec)
            if abs(latitude) > MAX_ECLIPTIC_LATITUDE: continue
            found.append({'key': digest([schema, night, round(ra, 2), round(dec, 2)])[:12], 'schema': schema, 'night': night, 'ra': ra, 'dec': dec,
                          'ecliptic_latitude': latitude, 'visits': [rows[j] for j in members],
                          'span_minutes': (rows[members[-1]]['mjd_utc'] - rows[members[0]]['mjd_utc']) * 1440})
    return sorted(found, key=lambda g: (g['schema'] != 'dp1', abs(g['ecliptic_latitude']), -len(g['visits'])))


def tiles(group):
    """Tile centres covering the focal plane; each tile is one review unit."""
    step, reach = 2 * TILE_RADIUS * .85, 1.6
    out = []
    for dy in [k * step for k in range(-3, 4)]:
        for dx in [k * step for k in range(-3, 4)]:
            if math.hypot(dx, dy) <= reach:
                out.append({'ra': (group['ra'] + dx / max(math.cos(math.radians(group['dec'])), .05)) % 360, 'dec': max(-89.9, min(89.9, group['dec'] + dy))})
    return sorted(out, key=lambda t: math.hypot(t['ra'] - group['ra'], t['dec'] - group['dec']))


def fields(directory):
    """Cached once a day: every candidate tile across the schemas, nearest the ecliptic first."""
    cache = Path(directory) / 'rubin-fields.json'
    saved = read_json(cache)
    if saved and saved.get('generated_at', '') > now()[:10]: return saved['items']
    items = []
    for schema in SCHEMAS:
        rows = query(f"SELECT visit,band,ra,dec,expMidptMJD,expTime FROM {schema}.Visit")
        visits = [{'visit': int(r['visit']), 'band': r['band'], 'ra': float(r['ra']), 'dec': float(r['dec']),
                   'mjd_utc': float(r['expMidptMJD']) - TAI_MINUS_UTC / 86400, 'exptime': float(r['expTime'] or 0)} for r in rows if r['ra'] is not None and r['expMidptMJD'] is not None]
        for group in groups(visits, schema):
            for index, tile in enumerate(tiles(group)):
                items.append({'key': f"{group['key']}-{index:02d}", 'group': group['key'], 'schema': schema, 'ra': tile['ra'], 'dec': tile['dec'],
                              'night': group['night'], 'ecliptic_latitude': group['ecliptic_latitude'], 'visits': group['visits'], 'span_minutes': group['span_minutes'],
                              'date': _date(group['visits'][0]['mjd_utc'])})
    atomic_json(cache, {'generated_at': now(), 'items': items})
    return items


def _date(mjd):
    from astropy.time import Time
    return Time(mjd, format='mjd', scale='utc').isot[:10]


def next_field(manager, owner):
    """The next tile for this account; the cursor only moves forward."""
    items = fields(manager.shared.root / 'rubin')
    if not items: raise ArchiveError('Rubin has no repeated pointings near the ecliptic yet')
    cursor_file = manager.directory(owner) / 'rubin-cursor.json'
    position = read_json(cursor_file, {}).get('position', 0)
    if position >= len(items): raise ArchiveError('Every Rubin tile has been loaded; new data arrives with the next data preview')
    atomic_json(cursor_file, {'position': position + 1, 'updated_at': now()})
    return items[position]


def cone(ra, dec, mjd_utc, directory):
    """SkyBoT for Rubin (X05); mirrors the DECam query without touching its versioned code."""
    params = {'RA': ra, 'DEC': dec, 'SR': TILE_RADIUS + .05, 'TIME': mjd_utc + 2400000.5, '-observer': STATION, '-filter': 0,
              '-objFilter': '111', '-refsys': 'EQJ2000', '-mime': 'json', '-output': 'all', '-from': 'ExoplanetWorld'}
    path = Path(directory) / (digest(params) + '.json')
    receipt = read_json(path.with_suffix('.receipt.json'))
    if receipt and path.exists():
        if file_hash(path) != receipt['sha256']: raise ArchiveError('Known-object evidence failed its checksum')
        raw = path.read_bytes()
    else:
        raw = download(SKYBOT, params=params, limit=2_000_000)
        path.parent.mkdir(parents=True, exist_ok=True)
        known.parse(raw)
        path.write_bytes(raw)
        receipt = {'endpoint': SKYBOT, 'parameters': params, 'retrieved_at': now(), 'sha256': file_hash(path)}
        atomic_json(path.with_suffix('.receipt.json'), receipt)
    return known.parse(raw), receipt


def _utc(mjd):
    from astropy.time import Time
    return Time(mjd, format='mjd', scale='utc').isot + 'Z'


def run(field, directory, checkpoint=lambda: None, progress=lambda message: None):
    directory = Path(directory)
    visits = {int(v['visit']): v for v in field['visits']}
    schema = field['schema']
    progress('Reading Rubin detections')
    rows = query(f"SELECT visit,detector,diaSourceId,ssObjectId,diaObjectId,reliability,trailLength,ra,dec,midpointMjdTai,snr,psfFlux,psfFluxErr,band FROM {schema}.DiaSource "
                 f"WHERE visit IN ({','.join(map(str, visits))}) AND CONTAINS(POINT('ICRS',ra,dec),CIRCLE('ICRS',{field['ra']},{field['dec']},{TILE_RADIUS}))=1", 400000)
    checkpoint()
    linked = [r for r in rows if r.get('ssObjectId')]
    candidates = [r for r in rows if not r.get('ssObjectId') and (r.get('reliability') or 0) >= RELIABILITY and (r.get('snr') or 0) >= MIN_SNR and r.get('ra') is not None]
    if len(candidates) > LIMITS.max_detections:
        candidates = sorted(candidates, key=lambda r: -(r.get('snr') or 0))[:LIMITS.max_detections]
    detections = [{'id': str(r['diaSourceId']), 'exposure': str(r['visit']), 'mjd_utc': float(r['midpointMjdTai']) - TAI_MINUS_UTC / 86400, 'ra': float(r['ra']), 'dec': float(r['dec'])} for r in candidates]
    by_id = {str(r['diaSourceId']): r for r in candidates}
    progress('Linking motion')
    result = associate(detections, limits=LIMITS)
    found = result.pop('tracks')
    catalogs, receipts, failures = {}, [], []
    if found:
        for index, visit in enumerate(visits.values()):
            checkpoint(); progress(f'Checking known objects {index + 1} / {len(visits)}')
            try:
                catalog, receipt = cone(field['ra'], field['dec'], visit['mjd_utc'], directory / 'known')
                catalogs[str(visit['visit'])] = catalog; receipts.append(receipt)
            except ArchiveError as exc: failures.append({'exposure': str(visit['visit']), 'reason': str(exc)})
    tracks = []
    for track in found:
        observations = []
        for identity in track['detection_ids']:
            r = by_id[identity]; visit = visits[int(r['visit'])]; mjd = float(r['midpointMjdTai']) - TAI_MINUS_UTC / 86400
            snr = float(r.get('snr') or 0)
            observations.append({'id': identity, 'exposure': str(r['visit']), 'detector': r.get('detector'), 'mjd_utc': mjd, 'ra': float(r['ra']), 'dec': float(r['dec']),
                                 'uncertainty_arcsec': max(.1, .7 / max(snr, 1)) if snr else .3, 'snr': snr, 'flux': r.get('psfFlux'), 'flux_error': r.get('psfFluxErr'),
                                 'band': r.get('band') or visit.get('band'), 'trail_length': r.get('trailLength'), 'date_utc': _utc(mjd), 'exptime': visit.get('exptime'),
                                 'catalog_id': '', 'expname': str(r['visit'])})
        tracks.append({**track, 'id': digest(track['detection_ids'])[:20], 'station': STATION, 'observations': observations, **identification.classify(observations, catalogs)})
    tracks.sort(key=lambda t: ({'unmatched': 0, 'unchecked': 1, 'ambiguous': 2, 'catalog_match': 3}[t['catalog_status']], t['id']))
    return {**result, 'tracks': tracks, 'search': {'date': field['date'], 'ra': field['ra'], 'dec': field['dec'], 'width_arcmin': TILE_RADIUS * 120},
            'method': METHOD, 'schema': schema, 'rubin': {'detections': len(rows), 'linked_by_rubin': len(linked), 'candidates': len(candidates), 'visits': len(visits)},
            'known_object_queries': receipts, 'known_object_failures': failures, 'source': {'service': 'Rubin Science Platform TAP', 'table': f'{schema}.DiaSource', 'retrieved_at': now()},
            'observatory': {'mpc_code': STATION, 'telescope': 'Simonyi Survey Telescope / ' + ('LSSTComCam' if schema == 'dp1' else 'LSSTCam')},
            'coordinate_frame': 'ICRS', 'time_scale': 'UTC', 'created_at': now(),
            'scope': "Difference-image detections Rubin's pipeline did not link to a known object, linked here into straight tracks. Unmatched tracks are unconfirmed; positions are Rubin catalog values, not remeasured."}


def _cutout(visit, detector, ra, dec, radius):
    """A FITS cutout of one visit image through datalink and SODA; needs a token with read:image."""
    import xml.etree.ElementTree as ET
    rows = query(f"SELECT access_url FROM ivoa.ObsCore WHERE dataproduct_subtype='lsst.visit_image' AND lsst_visit={int(visit)} AND lsst_detector={int(detector)}", 5)
    if not rows: raise ArchiveError('Rubin serves no image for this visit yet')
    headers = {'Authorization': 'Bearer ' + token()}
    try:
        links = requests.get(rows[0]['access_url'], headers=headers, timeout=(20, 120))
        if links.status_code == 403: raise ArchiveError('The Rubin token lacks image access (read:image)')
        links.raise_for_status()
        service = _soda(links.content)
        cut = requests.get(service['url'], params={'ID': service['id'], 'CIRCLE': f'{ra} {dec} {radius}'}, headers=headers, timeout=(20, 300))
        if cut.status_code == 403: raise ArchiveError('The Rubin token lacks image access (read:image)')
        cut.raise_for_status()
        if not cut.content.startswith(b'SIMPLE'): raise ArchiveError('Rubin returned no FITS cutout for this visit')
        return cut.content
    except requests.RequestException:
        raise ArchiveError('Rubin image service did not answer; retry later') from None


def _soda(document):
    """The image-pixels SODA service and dataset ID from a datalink VOTable."""
    import xml.etree.ElementTree as ET
    ns = '{http://www.ivoa.net/xml/VOTable/v1.3}'
    try: root = ET.fromstring(document)
    except ET.ParseError: raise ArchiveError('Rubin returned an unreadable datalink document') from None
    chosen = None
    for resource in root.iter(ns + 'RESOURCE'):
        if resource.attrib.get('utype') != 'adhoc:service': continue
        params = {p.attrib.get('name'): p.attrib.get('value') for p in resource.iter(ns + 'PARAM')}
        if not params.get('accessURL') or not params.get('ID'): continue
        if 'SODA' not in (params.get('standardID') or ''): continue
        detail = params.get('CUTOUTDETAIL', 'Image')
        if chosen is None or detail == 'Image': chosen = {'url': params['accessURL'], 'id': params['ID']}
    if not chosen: raise ArchiveError('Rubin returned no cutout service for this image')
    return chosen


def images(track, directory, checkpoint=lambda: None):
    """Render the track's visits on one sky grid, as the DECam candidate viewer expects."""
    import numpy as np
    from PIL import Image
    from astropy.io import fits
    from astropy.wcs import WCS
    from astropy.wcs.utils import pixel_to_skycoord, skycoord_to_pixel
    from astropy.coordinates import SkyCoord
    import astropy.units as u
    from scipy.ndimage import map_coordinates
    directory = Path(directory); directory.mkdir(parents=True, exist_ok=True)
    observations = track['observations']
    center = (float(np.angle(np.mean(np.exp(1j * np.deg2rad([o['ra'] for o in observations]))), deg=True) % 360), float(np.mean([o['dec'] for o in observations])))
    width, scale = 320, .2
    target = WCS(naxis=2); target.wcs.crpix = [160.5, 160.5]; target.wcs.cdelt = [-scale / 3600, scale / 3600]; target.wcs.crval = center; target.wcs.ctype = ['RA---TAN', 'DEC--TAN']
    yy, xx = np.mgrid[:width, :width]; sky = pixel_to_skycoord(xx, yy, target).icrs
    displays, frames = [], []
    for index, obs in enumerate(observations):
        checkpoint()
        raw = _cutout(obs['exposure'], obs['detector'], obs['ra'], obs['dec'], width * scale / 3600)
        with fits.open(io.BytesIO(raw)) as hdus:
            hdu = next(h for h in hdus if h.data is not None and getattr(h.data, 'ndim', 0) == 2)
            data, wcs = np.array(hdu.data, dtype=float), WCS(hdu.header).celestial
        x, y = skycoord_to_pixel(sky, wcs)
        displays.append(map_coordinates(data, [y, x], order=1, cval=np.nan, mode='constant'))
        mx, my = skycoord_to_pixel(SkyCoord(obs['ra'] * u.deg, obs['dec'] * u.deg), target)
        frames.append({'index': index, 'marker': [float(mx), float(width - 1 - my)], 'width': width, 'scale_arcsec_pixel': scale,
                       'date_utc': obs['date_utc'], 'mjd_utc': obs['mjd_utc'], 'sha256': digest(raw.hex()), 'visit': obs['exposure']})
    from .steps import DISPLAY, level, quantize
    displays, skies = level(displays)  # Each visit's own sky, removed before the common stretch.
    stack = np.stack(displays); finite = stack[np.isfinite(stack)]
    if not len(finite): raise ArchiveError('Rubin cutouts have no usable pixels')
    low, high = np.percentile(finite, [5, 99.5])
    if high <= low: raise ArchiveError('Rubin cutouts have no usable intensity range')
    for i, display in enumerate(displays):
        scaled = np.nan_to_num(np.clip((display - low) / (high - low), 0, 1), nan=0)
        Image.fromarray(np.uint8(np.flipud(scaled) * 255)).save(directory / f'frame-{i}.png')
    for frame, display in zip(frames, quantize(displays, directory, skies)):
        frame.update(display)
    atomic_json(directory / 'images.json', {'state': 'ready', 'version': METHOD, 'frames': frames, 'north_up': True, 'center': list(center), 'pixels': True, 'display': DISPLAY,
                                            'stretch': {'low': float(low), 'high': float(high)}, 'source': 'Rubin visit images'})
