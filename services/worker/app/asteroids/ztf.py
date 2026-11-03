"""ZTF precovery: find a known asteroid in public ZTF images and measure it (station I41).

JPL Horizons gives the ephemeris and its uncertainty, IRSA's image service the
images whose footprint contains the prediction, and IRSA cutouts the pixels.
Positions are measured server-side at the spot a reviewer marks.
"""
import io
import json
import math
import re
from datetime import datetime
from pathlib import Path

from . import identification, jpl, known
from .archive import ArchiveError, download
from ..rubin.storage import atomic_json, digest, file_hash, now, read_json

IBE = 'https://irsa.ipac.caltech.edu/ibe/search/ztf/products/sci'
DATA = 'https://irsa.ipac.caltech.edu/ibe/data/ztf/products/sci'
SKYBOT = 'https://ssp.imcce.fr/webservices/skybot/api/conesearch.php'
STATION = 'I41'
FIRST_NIGHT = '2018-03-17'
LIMIT_MAGNITUDE = 21.0
WINDOW_DAYS = 15
MAX_IMAGES = 40
MAX_WINDOWS = 16  # brightest stretches first; a bright main-belt object would otherwise mean hundreds of searches
CUTOUT_ARCSEC = 240
WIDTH, SCALE = 320, 1.0  # preview pixels and arcsec per pixel
DETECTION_BITS = 2 | 2048  # ZTF mask bits that only say a source was extracted there
DESIGNATION = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ()/'-]{0,29}")
BANDS = {'zg': 'g', 'zr': 'r', 'zi': 'i'}


def clean(designation):
    value = ' '.join(str(designation).split())
    if not DESIGNATION.fullmatch(value): raise ArchiveError('Enter an asteroid number or designation, such as 2009 SD403')
    return value


def slug(designation):
    return re.sub(r'[^a-z0-9]+', '-', designation.lower()).strip('-')


def _number(value):
    try: return float(value)
    except (TypeError, ValueError): return None


def ephemeris(designation, start=FIRST_NIGHT, stop=None):
    """Daily position, magnitude and 3-sigma uncertainty from Palomar."""
    params = {'format': 'json', 'COMMAND': f"'{jpl._command(designation)}'", 'OBJ_DATA': 'NO', 'MAKE_EPHEM': 'YES', 'EPHEM_TYPE': 'OBSERVER',
              'CENTER': f"'{STATION}'", 'START_TIME': f"'{start}'", 'STOP_TIME': f"'{stop or now()[:10]}'", 'STEP_SIZE': "'1 d'",
              'QUANTITIES': "'1,9,36'", 'ANG_FORMAT': "'DEG'", 'CSV_FORMAT': "'YES'", 'TIME_TYPE': "'UT'"}
    raw = download(jpl.HORIZONS, params=params, limit=20_000_000)
    try: text = json.loads(raw)['result']
    except (ValueError, KeyError): raise ArchiveError('JPL Horizons returned an unreadable ephemeris') from None
    if '$$SOE' not in text:
        raise ArchiveError('JPL Horizons does not know this designation' if 'No matches' in text or 'Cannot find' in text else 'JPL Horizons could not produce an ephemeris')
    rows = []
    for line in text.split('$$SOE', 1)[1].split('$$EOE', 1)[0].splitlines():
        cells = [c.strip() for c in line.split(',')]
        if len(cells) < 9: continue
        try: moment = datetime.strptime(cells[0][:17], '%Y-%b-%d %H:%M')
        except ValueError: continue
        ra, dec = _number(cells[3]), _number(cells[4])
        if ra is None or dec is None: continue
        from astropy.time import Time
        sigma = [v for v in (_number(cells[7]), _number(cells[8])) if v is not None]
        rows.append({'jd': float(Time(moment, scale='utc').jd), 'ra': ra, 'dec': dec, 'vmag': _number(cells[5]), 'sigma3_arcsec': max(sigma) if sigma else None})
    if not rows: raise ArchiveError('JPL Horizons produced an empty ephemeris')
    return rows


def windows(rows, limit=LIMIT_MAGNITUDE):
    """Stretches of nights when the object is bright enough, each a search box."""
    bright = [r for r in rows if r['vmag'] is not None and r['vmag'] <= limit]
    out = []
    for r in bright:
        if out and r['jd'] - out[-1]['rows'][0]['jd'] <= WINDOW_DAYS and r['jd'] - out[-1]['rows'][-1]['jd'] <= 2: out[-1]['rows'].append(r)
        else: out.append({'rows': [r]})
    for w in out:
        ras = [r['ra'] for r in w['rows']]; decs = [r['dec'] for r in w['rows']]
        wrap = max(ras) - min(ras) > 180
        if wrap: ras = [ra - 360 if ra > 180 else ra for ra in ras]
        dec = sum(decs) / len(decs); cos = max(math.cos(math.radians(dec)), .05)
        w.update(ra=(sum(ras) / len(ras)) % 360, dec=dec, width=min(60, (max(ras) - min(ras)) * cos + 1.0), height=min(60, max(decs) - min(decs) + 1.0),
                 start=w['rows'][0]['jd'] - .5, stop=w['rows'][-1]['jd'] + .5)
    return out


def _inside(ra, dec, corners):
    """Point in a quadrant's footprint, in a local flat frame around the point."""
    cos = max(math.cos(math.radians(dec)), .05)
    pts = [(((c[0] - ra + 180) % 360 - 180) * cos, c[1] - dec) for c in corners]
    sign = None
    for i in range(4):
        (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % 4]
        cross = (x2 - x1) * (0 - y1) - (y2 - y1) * (0 - x1)
        if abs(cross) < 1e-12: continue
        if sign is None: sign = cross > 0
        elif (cross > 0) != sign: return False
    return True


def _url(row):
    f = row['filefracday']
    return f"{DATA}/{f[:4]}/{f[4:8]}/{f[8:]}/ztf_{f}_{int(row['field']):06d}_{row['filtercode']}_c{int(row['ccdid']):02d}_o_q{row['qid']}_sciimg.fits"


def images(designation, rows, checkpoint=lambda: None, progress=lambda message: None):
    """Public ZTF images whose footprint holds the predicted position, with exact predictions."""
    import csv
    found = {}; failures = 0
    boxes = sorted(windows(rows), key=lambda b: min(r['vmag'] for r in b['rows']))[:MAX_WINDOWS]
    for index, box in enumerate(boxes):
        checkpoint(); progress(f'Searching ZTF images {index + 1} / {len(boxes)}')
        try:
            raw = download(IBE, params={'POS': f"{box['ra']:.5f},{box['dec']:.5f}", 'SIZE': f"{box['width']:.3f},{box['height']:.3f}", 'INTERSECT': 'OVERLAPS', 'ct': 'csv',
                                        'COLUMNS': 'obsjd,filtercode,field,ccdid,qid,filefracday,maglimit,seeing,ra1,dec1,ra2,dec2,ra3,dec3,ra4,dec4',
                                        'WHERE': f"obsjd>{box['start']:.4f} and obsjd<{box['stop']:.4f}"}, limit=50_000_000)
        except ArchiveError:
            failures += 1
            if failures == len(boxes): raise
            continue
        text = raw.decode('utf-8', 'replace')
        if text.lstrip().startswith('<'): raise ArchiveError('The ZTF image service rejected the search')
        for r in csv.DictReader(io.StringIO(text)):
            if not r.get('filefracday') or r.get('filtercode') not in BANDS: continue
            key = f"{r['filefracday']}_{int(r['field']):06d}_{r['filtercode']}_c{int(r['ccdid']):02d}_q{r['qid']}"
            found.setdefault(key, {'id': key, 'obsjd': float(r['obsjd']), 'filter': r['filtercode'], 'band': BANDS[r['filtercode']], 'field': int(r['field']), 'ccdid': int(r['ccdid']), 'qid': int(r['qid']),
                                   'maglimit': _number(r.get('maglimit')), 'seeing': _number(r.get('seeing')), 'url': _url(r),
                                   'corners': [(float(r[f'ra{i}']), float(r[f'dec{i}'])) for i in (1, 2, 3, 4)]})
    candidates = sorted(found.values(), key=lambda i: i['obsjd'])
    kept = []
    for start in range(0, len(candidates), 50):
        chunk = candidates[start:start + 50]
        checkpoint(); progress(f'Predicting positions {min(start + 50, len(candidates))} / {len(candidates)}')
        exact = jpl.horizons(designation, [{'exposure': c['id'], 'mjd_utc': c['obsjd'] - 2400000.5} for c in chunk], observer=STATION)
        if exact.get('state') != 'complete': raise ArchiveError('JPL Horizons could not predict positions at the image times')
        for c, e in zip(chunk, exact['epochs']):
            if _inside(e['ra'], e['dec'], c['corners']):
                near = min(rows, key=lambda r: abs(r['jd'] - c['obsjd']))
                kept.append({k: v for k, v in c.items() if k != 'corners'} | {'predicted': {'ra': e['ra'], 'dec': e['dec'], 'sigma3_arcsec': e['sigma3_arcsec'], 'vmag': near['vmag']}})
    kept.sort(key=lambda i: (i['predicted']['vmag'] if i['predicted']['vmag'] is not None else 99, i['obsjd']))
    return sorted(kept[:MAX_IMAGES], key=lambda i: i['obsjd'])


def _fetch(url, path, center, size):
    receipt_path = path.with_suffix('.receipt.json'); receipt = read_json(receipt_path)
    if receipt and path.exists() and file_hash(path) == receipt['sha256']: return path.read_bytes()
    raw = download(url, params={'center': f'{center[0]:.6f},{center[1]:.6f}', 'size': f'{size}arcsec', 'gzip': 'false'}, limit=8_000_000)
    if not raw.startswith(b'SIMPLE'): raise ArchiveError('The ZTF cutout service returned no image here')
    path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(raw)
    atomic_json(receipt_path, {'url': url, 'center': list(center), 'size_arcsec': size, 'retrieved_at': now(), 'sha256': file_hash(path)})
    return raw


def frame(image, directory):
    """Science and mask cutouts around the prediction, as the centroid code expects."""
    import numpy as np
    from astropy.io import fits
    from astropy.wcs import WCS
    directory = Path(directory); center = (image['predicted']['ra'], image['predicted']['dec'])
    science = _fetch(image['url'], directory / f"{image['id']}-sci.fits", center, CUTOUT_ARCSEC)
    try: mask_raw = _fetch(image['url'].replace('sciimg', 'mskimg'), directory / f"{image['id']}-msk.fits", center, CUTOUT_ARCSEC)
    except ArchiveError: mask_raw = None
    with fits.open(io.BytesIO(science)) as hdus:
        hdu = next(h for h in hdus if h.data is not None and getattr(h.data, 'ndim', 0) == 2)
        data, header = np.array(hdu.data, dtype=float), hdu.header
    mask = ~np.isfinite(data)
    if mask_raw:
        with fits.open(io.BytesIO(mask_raw)) as hdus:
            bits = next(h.data for h in hdus if h.data is not None and getattr(h.data, 'ndim', 0) == 2)
        if bits.shape == data.shape: mask |= (np.asarray(bits).astype(np.int64) & ~DETECTION_BITS) != 0
    saturate = _number(header.get('SATURATE'))
    if saturate: mask |= data >= saturate
    scale = _number(header.get('PIXSCALE')) or 1.012
    exptime = _number(header.get('EXPTIME')) or 30.0
    start = _number(header.get('OBSMJD'))
    if start is None: raise ArchiveError('The ZTF image lacks its observation time')
    header['GAINA'] = _number(header.get('GAIN')) or 6.2
    return {'id': image['id'], 'data': data, 'mask': mask, 'wcs': WCS(header).celestial, 'header': header, 'fwhm': max(1.5, (_number(header.get('SEEING')) or 2.0) / scale),
            'exptime': exptime, 'mjd_utc': start + exptime / 172800, 'magzp': _number(header.get('MAGZP')), 'band': image['band'], 'filter': header.get('FILTER')}


def grid(center):
    from astropy.wcs import WCS
    target = WCS(naxis=2); target.wcs.crpix = [WIDTH / 2 + .5, WIDTH / 2 + .5]; target.wcs.cdelt = [-SCALE / 3600, SCALE / 3600]
    target.wcs.crval = list(center); target.wcs.ctype = ['RA---TAN', 'DEC--TAN']
    return target


def render(image, loaded, directory):
    """A north-up preview centred on the prediction; the marker is the predicted spot."""
    import numpy as np
    from PIL import Image
    from astropy.wcs.utils import pixel_to_skycoord, skycoord_to_pixel
    from scipy.ndimage import map_coordinates
    directory = Path(directory); directory.mkdir(parents=True, exist_ok=True)
    center = (image['predicted']['ra'], image['predicted']['dec']); target = grid(center)
    yy, xx = np.mgrid[:WIDTH, :WIDTH]; sky = pixel_to_skycoord(xx, yy, target).icrs
    x, y = skycoord_to_pixel(sky, loaded['wcs'])
    display = map_coordinates(np.where(loaded['mask'], np.nan, loaded['data']), [y, x], order=1, cval=np.nan, mode='constant')
    finite = display[np.isfinite(display)]
    if finite.size < WIDTH * WIDTH / 4: raise ArchiveError('The prediction falls outside this image')
    low, high = np.percentile(finite, [5, 99.5])
    if high <= low: raise ArchiveError('This cutout has no usable intensity range')
    scaled = np.nan_to_num(np.clip((display - low) / (high - low), 0, 1), nan=0)
    Image.fromarray(np.uint8(np.flipud(scaled) * 255)).save(directory / f"{image['id']}.png")
    return {'width': WIDTH, 'scale_arcsec_pixel': SCALE, 'marker': [WIDTH / 2, WIDTH / 2], 'north_up': True, 'stretch': {'low': float(low), 'high': float(high)}, 'coverage': float(finite.size / (WIDTH * WIDTH))}


def measure(image, loaded, x, y):
    """Centroid at the marked preview spot; the result carries ZTF's own zero point."""
    from astropy.wcs.utils import pixel_to_skycoord
    from .manual_pixels import measure as measure_source
    target = grid((image['predicted']['ra'], image['predicted']['dec']))
    sky = pixel_to_skycoord(x * WIDTH - .5, (1 - y) * WIDTH - .5, target).icrs
    found, reason = measure_source(loaded, (float(sky.ra.deg), float(sky.dec.deg)))
    if not found: raise ArchiveError(f'No measurable source at that spot: {reason[0].lower()}{reason[1:]}. Mark the object more precisely or skip this image')
    from astropy.time import Time
    flux = found['flux']
    return {**{k: found[k] for k in ('id', 'exposure', 'mjd_utc', 'ra', 'dec', 'snr', 'flux', 'uncertainty_arcsec')}, 'exptime': loaded['exptime'],
            'date_utc': Time(loaded['mjd_utc'], format='mjd', scale='utc').isot + 'Z', 'band': loaded['band'], 'catalog_id': '', 'expname': image['id'],
            'mag': loaded['magzp'] - 2.5 * math.log10(flux) if loaded['magzp'] and flux > 0 else None,
            'mag_uncertainty': 2.5 / math.log(10) / found['snr'] if found['snr'] > 0 else None, 'station': STATION}


def run(job, directory, checkpoint=lambda: None, progress=lambda message: None):
    directory = Path(directory); designation = job['designation']
    progress('Asking JPL for the ephemeris')
    rows = ephemeris(designation)
    checkpoint()
    found = images(designation, rows, checkpoint, progress)
    out = []
    for index, image in enumerate(found):
        checkpoint(); progress(f'Fetching ZTF cutouts {index + 1} / {len(found)}')
        try:
            loaded = frame(image, directory / 'ztf' / 'fits')
            shown = render(image, loaded, directory / 'ztf' / 'previews')
            out.append({**image, 'render': shown, 'exptime': loaded['exptime'], 'mjd_utc': loaded['mjd_utc'], 'magzp': loaded['magzp'], 'available': True})
        except ArchiveError as exc:
            out.append({**image, 'available': False, 'reason': str(exc)})
    bright = [r for r in rows if r['vmag'] is not None and r['vmag'] <= LIMIT_MAGNITUDE]
    return {'designation': designation, 'station': STATION, 'images': out, 'ephemeris_days': len(rows), 'bright_days': len(bright), 'limit_magnitude': LIMIT_MAGNITUDE,
            'uncertainty_now_arcsec': rows[-1]['sigma3_arcsec'], 'source': {'images': 'IRSA ZTF public science images', 'ephemeris': 'JPL Horizons', 'retrieved_at': now()},
            'scope': 'Predicted positions of a catalogued asteroid in public ZTF images; measurements are provisional until the MPC fits them.'}


def cone(ra, dec, mjd_utc, directory):
    """SkyBoT from Palomar; the DECam query stays untouched because it is hash-versioned."""
    params = {'RA': ra, 'DEC': dec, 'SR': .1, 'TIME': mjd_utc + 2400000.5, '-observer': STATION, '-filter': 0, '-objFilter': '111',
              '-refsys': 'EQJ2000', '-mime': 'json', '-output': 'all', '-from': 'ExoplanetWorld'}
    path = Path(directory) / (digest(params) + '.json'); receipt = read_json(path.with_suffix('.receipt.json'))
    if receipt and path.exists():
        if file_hash(path) != receipt['sha256']: raise ArchiveError('Known-object evidence failed its checksum')
        raw = path.read_bytes()
    else:
        raw = download(SKYBOT, params=params, limit=2_000_000); known.parse(raw)
        path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(raw)
        atomic_json(path.with_suffix('.receipt.json'), {'endpoint': SKYBOT, 'parameters': params, 'retrieved_at': now(), 'sha256': file_hash(path)})
    return known.parse(raw)


def track(designation, observations, directory):
    """Identify the measured positions; the typed designation is the target."""
    catalogs = {}; failures = []
    for o in observations:
        try: catalogs[o['exposure']] = cone(o['ra'], o['dec'], o['mjd_utc'], Path(directory) / 'known')
        except ArchiveError as exc: failures.append({'exposure': o['exposure'], 'reason': str(exc)})
    wanted = designation.replace(' ', '').lower()
    target = next((row['id'] for rows in catalogs.values() for row in rows if wanted in {row['id'].replace(' ', '').lower(), row['name'].replace(' ', '').lower()}), designation)
    observations = sorted(observations, key=lambda o: o['mjd_utc'])
    span = (observations[-1]['mjd_utc'] - observations[0]['mjd_utc']) * 1440
    return {'id': digest([designation, [o['exposure'] for o in observations]])[:20], 'observations': observations, 'target': target, 'station': STATION,
            'rate_arcsec_hour': None, 'rms_arcsec': None, 'span_minutes': span, 'known_object_failures': failures,
            'calibration': {'astrometric_catalog': ['Gaia DR2'], 'photometric_catalog': ['Pan-STARRS1'], 'bands': sorted({o['band'] for o in observations}), 'programs': None, 'observers': ['ZTF'], 'images': len(observations)},
            **identification.classify(observations, catalogs, target)}
