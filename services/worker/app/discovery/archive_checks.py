"""Archive checks around an investigated signal.

Nearby Gaia DR3 stars bright enough to produce the TESS depth, known variable
stars at the signal's period, ZTF and Rubin photometry of those stars at the
predicted transit times, and public LCO frames taken during predicted transits.
Every response is saved with its query and SHA-256. The thresholds in POLICY are
stated conventions, not a calibrated false-positive probability.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import logging
import math
import os
import time

import numpy as np

from .archive import ArchiveError, cached_json, request_bytes

VERSION = 'archive-checks-4'
RADIUS_ARCSEC = 150  # TFOP SG1's 2.5′ nearby-eclipsing-binary search radius
TESS_PIXEL_ARCSEC = 21
GAIA_EPOCH_BTJD = 389.  # J2016.0, Gaia DR3's reference epoch
PERIOD_RATIOS = (1 / 3, 1 / 2, 1, 2, 3)
POLICY = {
    'version': VERSION, 'radius_arcsec': RADIUS_ARCSEC,
    'brightness': 'Gaia DR3 G_RP approximates the TESS band; sources without G_RP use G − 1, a bright bound for most stars.',
    'could_cause': 'A star can cause the signal if a total eclipse of it would produce the TESS depth: depth × 10^(0.4 ΔRP) ≤ 1.',
    'timing': 'Points are used only where the 3σ timing uncertainty is under half the duration; σ(t)² = σ_epoch² + 2n·cov + n²σ_period².',
    'in_transit': 'The complete exposure must lie within half the duration less 3σ; clean baseline exposures lie beyond half the duration plus 3σ.',
    'depth_error': 'Equal-night depth means; measured scatter with a propagated reported-error floor for both the transit means and median baseline. Zero or missing precision cannot clear a source.',
    'eclipse': 'Depth ≥ 5σ and at least a quarter of the depth the star would need.',
    'cleared': 'Depth + 3σ below half the depth the star would need, allowing for colour differences between surveys.',
    'centroid': 'A star is also cleared when every trusted TESS difference-image fit places the source over 3σ from it, '
                'after moving both stars by their proper motions to that sector (Bryson et al. 2013).',
    'period_match': 'Catalog period within 0.2% of 1/3, 1/2, 1, 2 or 3 times the signal period.',
}
GAIA_TAP = 'https://gea.esac.esa.int/tap-server/tap/sync'
VIZIER_TAP = 'https://tapvizier.cds.unistra.fr/TAPVizieR/tap/sync'
ZTF_URL = 'https://irsa.ipac.caltech.edu/cgi-bin/ZTF/nph_light_curves'
ZTF_SATURATION_MAG = 12.5
ZTF_MIN_DECLINATION = -31
LCO_PAGES = 10
RUBIN_OBJECTS = 5
# Cerro Pachón; Rubin visit midpoints are MJD TAI.
RUBIN_SITE = (-70.7494, -30.2444, 2650.)


class Evidence:
    """Raw archive responses, compressed, with their request and hash."""

    def __init__(self, directory):
        self.folder = directory / 'archive-evidence'
        self.folder.mkdir(exist_ok=True)
        self.files = []

    def save(self, name, content, **request):
        path = self.folder / f'{name}.gz'
        path.write_bytes(gzip.compress(content, mtime=0))
        self.files.append({'file': f'archive-evidence/{name}.gz', 'sha256': hashlib.sha256(content).hexdigest(),
                           'bytes': len(content), 'retrieved_at': time.time(), **request})


def tap(evidence, name, url, query, *, timeout=60, max_bytes=8 * 1024**2):
    content = request_bytes(url, data={'REQUEST': 'doQuery', 'LANG': 'ADQL', 'FORMAT': 'csv', 'QUERY': query},
                            timeout=timeout, max_bytes=max_bytes)
    text = content.decode('utf-8-sig')
    if text.lstrip().startswith('<'):
        raise ArchiveError(f'{name} returned an error instead of a table.', failure_kind='service')
    evidence.save(f'{name}.csv', content, url=url, query=query)
    return [{key.strip('"\''): (value or '').strip() for key, value in row.items()} for row in csv.DictReader(io.StringIO(text))]


def number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def cone(ra, dec, radius_arcsec, ra_column='RAJ2000', dec_column='DEJ2000'):
    return f"1=CONTAINS(POINT('ICRS',{ra_column},{dec_column}),CIRCLE('ICRS',{ra:.8f},{dec:.8f},{radius_arcsec / 3600:.8f}))"


def offset_arcsec(ra, dec, ra0, dec0):
    dx = ((ra - ra0 + 180) % 360 - 180) * math.cos(math.radians(dec0)) * 3600
    return dx, (dec - dec0) * 3600


def separation(ra, dec, ra0, dec0):
    return math.hypot(*offset_arcsec(ra, dec, ra0, dec0))


def propagate(row, years):
    """Shift a position by its proper motion (mas/yr) over the given years."""
    pmra, pmdec = row.get('pmra') or 0, row.get('pmdec') or 0
    return (row['ra'] + pmra * years / 3.6e6 / max(math.cos(math.radians(row['dec'])), 1e-6),
            row['dec'] + pmdec * years / 3.6e6)


def ephemeris(result, candidate):
    """Period, BJD_TDB epoch, duration and the epoch/period covariance when it is known."""
    joint = next((s for s in result.get('followup', {}).get('joint', {}).get('signals', [])
                  if s.get('rank') == candidate['rank'] and s.get('status') == 'refined' and s.get('best')), None)
    fitted = result.get('ephemeris_fit') if (result.get('ephemeris_fit') or {}).get('status') == 'refined' else None
    for fit, source in ((joint, 'TESS joint fit'), (fitted, 'TESS joint fit (no catalog errors)')):
        if fit and fit.get('best') and fit['best'].get('epoch_period_covariance') is not None:
            best = fit['best']
            # A preferred half/double-period fit is an alternate event sequence,
            # not permission to combine its archive passes with the seed's vetting.
            if abs(best['period_days'] / candidate['period_days'] - 1) >= .01:
                continue
            if fitted is fit and result.get('catalog_timing', {}).get('status', 'clear') != 'clear':
                continue
            return {'period': best['period_days'], 'epoch': best['epoch_btjd'] + 2457000, 'duration': best['duration_hours'] / 24,
                    'covariance': np.asarray(best['epoch_period_covariance'], dtype=float).tolist(), 'source': source}
    seed = result.get('candidate_source') or {}
    value = {'period': candidate['period_days'], 'epoch': candidate['epoch_btjd'] + 2457000,
             'duration': candidate['duration_hours'] / 24, 'covariance': None, 'source': 'no uncertainties'}
    if seed.get('period_error_days') is not None and seed.get('epoch_error_days') is not None:
        value.update(covariance=[[seed['epoch_error_days'] ** 2, 0.], [0., seed['period_error_days'] ** 2]],
                     source=('SPOC TCE' if seed.get('source') == 'TCE' else 'TOI') + ' errors')
    return value


def timing(eph, bjd):
    """Offset from the nearest predicted mid-transit and its 1σ uncertainty, in days."""
    bjd = np.asarray(bjd, dtype=float)
    cycles = np.rint((bjd - eph['epoch']) / eph['period'])
    offset = bjd - (eph['epoch'] + cycles * eph['period'])
    from .decision import valid_covariance
    if not valid_covariance(eph['covariance']):
        return cycles, offset, np.full(len(bjd), np.inf)
    (a, b), (_, c) = eph['covariance']
    return cycles, offset, np.sqrt(np.maximum(a + 2 * cycles * b + cycles ** 2 * c, 0))


def fold(bjd, flux, eph, required=None, *, exposure_days=None, flux_error=None):
    """Depth at the predicted transit times, with conservative per-event errors."""
    bjd, flux = np.asarray(bjd, dtype=float), np.asarray(flux, dtype=float)
    exposure = np.zeros(len(bjd)) if exposure_days is None else np.asarray(exposure_days, dtype=float)
    if exposure.shape != bjd.shape:
        raise ValueError('Exposure durations must match the photometry.')
    finite = np.isfinite(bjd) & np.isfinite(flux) & np.isfinite(exposure) & (exposure >= 0)
    errors = None if flux_error is None else np.asarray(flux_error, dtype=float)
    if errors is not None:
        if errors.shape != bjd.shape:
            raise ValueError('Reported uncertainties must match the photometry.')
        finite &= np.isfinite(errors) & (errors > 0)
    cycles, offset, sigma = timing(eph, bjd)
    half = eph['duration'] / 2
    usable = finite & (3 * sigma < half)
    inside = usable & (np.abs(offset) + exposure / 2 < half - 3 * sigma)
    outside = usable & (np.abs(offset) - exposure / 2 > half + 3 * sigma)
    events = len(np.unique(cycles[inside]))
    # Integer JD boundaries fall at UTC noon to good approximation, keeping
    # Chile/US night sequences together instead of splitting at midnight.
    nights = np.floor(bjd[inside])
    independent = len(np.unique(nights))
    value = {'points': int(len(bjd)), 'usable': int(usable.sum()), 'in_transit': int(inside.sum()), 'events': events,
             'independent_nights': independent, 'exposure_accounted': exposure_days is not None,
             'measurement_errors_accounted': errors is not None,
             'out_of_transit': int(outside.sum()), 'depth': None, 'error': None,
             'required_depth': required, 'verdict': 'insufficient'}
    if events < 2 or independent < 2 or inside.sum() < 5 or outside.sum() < 20:
        return value
    baseline = float(np.median(flux[outside]))
    if not baseline > 0:
        return value
    scatter = 1.4826 * float(np.median(np.abs(flux[outside] - baseline)))
    night_flux = np.array([np.mean(flux[inside][nights == night]) for night in np.unique(nights)])
    depth = 1 - float(np.mean(night_flux)) / baseline
    scatter = max(scatter, float(np.std(night_flux, ddof=1)))
    error = scatter / baseline * math.sqrt(1 / independent + 1 / outside.sum())
    if errors is not None:
        # The statistic uses equal-night means, not an inverse-variance mean.
        # Propagate each night's reported errors with those exact weights.
        night_variances = [np.sum(errors[inside][nights == night] ** 2) / np.sum(nights == night) ** 2
                           for night in np.unique(nights)]
        mean_variance = sum(night_variances) / independent ** 2
        # A Gaussian sample median has pi/2 times the mean's variance. Taking
        # the larger mean/median reported-error estimate is conservative for
        # heterogeneous errors; empirical scatter above remains another floor.
        baseline_variance = math.pi / 2 * max(np.mean(errors[outside] ** 2),
                                             np.median(errors[outside]) ** 2) / outside.sum()
        formal = math.sqrt(mean_variance / baseline ** 2
                           + (1 - depth) ** 2 * baseline_variance / baseline ** 2)
        error = max(error, formal)
    value.update(depth=depth, error=error)
    if required is None:
        value['verdict'] = 'measured'
    elif error > 0 and depth >= 5 * error and depth >= required / 4:
        value['verdict'] = 'eclipse'
    elif error > 0 and depth + 3 * error < required / 2:
        value['verdict'] = 'cleared'
    else:
        value['verdict'] = 'inconclusive'
    return value


def nearby_stars(star, depth, evidence):
    from .pixels import gaia_identity, gaia_neighbors
    gaia = gaia_neighbors(star)
    evidence.save('gaia-neighbors.csv', gaia['raw_csv'].encode(), url=gaia['url'], query=gaia['query'])
    identity = gaia_identity(star)
    rows = gaia['rows']
    target = next((r for r in rows if r['source_id'] == identity.get('gaia_dr3_id')), None)
    method = identity.get('method') or identity.get('reason')
    if target is None and star.get('tmag') is not None:
        # TIC positions are epoch 2000; Gaia DR3 positions are epoch 2016.
        ra0, dec0 = propagate(star, 16)
        close = [r for r in rows if separation(r['ra'], r['dec'], ra0, dec0) < 2
                 and r.get('phot_rp_mean_mag') is not None and abs(r['phot_rp_mean_mag'] - star['tmag']) < 1]
        if len(close) == 1:
            target = close[0]
            method = 'Only Gaia DR3 source within 2″ of the TIC position with G_RP within 1 mag of Tmag'
    ra0, dec0 = (target['ra'], target['dec']) if target else propagate(star, 16)
    motion = target if target else star
    target_mag = target['phot_rp_mean_mag'] if target and target.get('phot_rp_mean_mag') is not None else star.get('tmag')
    # Without a unique counterpart, every source this close may be the TIC star;
    # Gaia resolving two of them means TESS sees a blend of both.
    blended = [] if target else [r for r in rows if separation(r['ra'], r['dec'], ra0, dec0) < 2]
    stars = []
    for row in rows:
        distance = separation(row['ra'], row['dec'], ra0, dec0)
        if distance > RADIUS_ARCSEC or row is target or any(row is b for b in blended):
            continue
        magnitude = row['phot_rp_mean_mag'] if row.get('phot_rp_mean_mag') is not None else (
            row['phot_g_mean_mag'] - 1 if row.get('phot_g_mean_mag') is not None else None)
        required = depth * 10 ** (.4 * (magnitude - target_mag)) if None not in (magnitude, target_mag, depth) else None
        stars.append({'source_id': row['source_id'], 'ra': row['ra'], 'dec': row['dec'], 'pmra': row.get('pmra'), 'pmdec': row.get('pmdec'),
                      'separation_arcsec': distance, 'rp': row.get('phot_rp_mean_mag'), 'g': row.get('phot_g_mean_mag'),
                      'band': 'RP' if row.get('phot_rp_mean_mag') is not None else 'G − 1',
                      'required_depth': required, 'could_cause': required is None or required <= 1})
    stars.sort(key=lambda s: s['separation_arcsec'])
    target_info = None
    if target:
        target_info = {'source_id': target['source_id'], 'rp': target.get('phot_rp_mean_mag'), 'g': target.get('phot_g_mean_mag'), 'identity': method}
        query = ('SELECT source_id,ruwe,non_single_star,ipd_frac_multi_peak,phot_variable_flag FROM gaiadr3.gaia_source '
                 f'WHERE source_id={int(target["source_id"])}')
        try:
            from .pixels import gaia_query
            url, content = gaia_query(query, timeout=30, max_bytes=64 * 1024)
            evidence.save('gaia-target.csv', content, url=url, query=query)
            details = list(csv.DictReader(io.StringIO(content.decode('utf-8-sig'))))
            if details:
                target_info.update(ruwe=number(details[0].get('ruwe')), non_single_star=number(details[0].get('non_single_star')),
                                   ipd_frac_multi_peak=number(details[0].get('ipd_frac_multi_peak')),
                                   variable_flag=details[0].get('phot_variable_flag') or None)
        except ArchiveError as exc:
            target_info['quality_error'] = str(exc)
    return {'status': 'checked' if gaia['status'] == 'checked' else 'truncated', 'target': target_info, 'target_mag': target_mag,
            'target_band': 'RP' if target and target.get('phot_rp_mean_mag') is not None else 'Tmag', 'depth': depth,
            'center': {'ra': ra0, 'dec': dec0, 'epoch': 2016.0, 'pmra': motion.get('pmra'), 'pmdec': motion.get('pmdec')},
            'stars': stars, 'release': gaia['release'],
            'blended': [{'source_id': r['source_id'], 'rp': r.get('phot_rp_mean_mag'), 'g': r.get('phot_g_mean_mag'),
                         'separation_arcsec': separation(r['ra'], r['dec'], ra0, dec0)} for r in blended] if len(blended) > 1 else [],
            'identity': method if target else (identity.get('reason') or 'No unique Gaia DR3 counterpart')}


VARIABLE_CATALOGS = (
    ('VSX', VIZIER_TAP, 'SELECT TOP 200 Name,RAJ2000,DEJ2000,Type,Period FROM "B/vsx/vsx" WHERE {cone}', 'Name', 'Period'),
    ('ASAS-SN', VIZIER_TAP, 'SELECT TOP 200 "ASASSN-V",RAJ2000,DEJ2000,Type,Per FROM "II/366/catv2021" WHERE {cone}', 'ASASSN-V', 'Per'),
    ('ZTF', VIZIER_TAP, 'SELECT TOP 200 ID,RAJ2000,DEJ2000,Type,Per FROM "J/ApJS/249/18/table2" WHERE {cone}', 'ID', 'Per'),
    ('Gaia DR3', GAIA_TAP, 'SELECT TOP 200 e.source_id,g.ra,g.dec,1/e.frequency AS period FROM gaiadr3.vari_eclipsing_binary AS e '
     'JOIN gaiadr3.gaia_source AS g ON e.source_id=g.source_id WHERE {cone}', 'source_id', 'period'),
)
CATALOG_URLS = {'VSX': 'https://vizier.cds.unistra.fr/viz-bin/VizieR?-source=B/vsx', 'ASAS-SN': 'https://vizier.cds.unistra.fr/viz-bin/VizieR?-source=II/366',
                'ZTF': 'https://vizier.cds.unistra.fr/viz-bin/VizieR?-source=J/ApJS/249/18', 'Gaia DR3': 'https://gea.esac.esa.int/archive/'}


def binary_type(catalog, kind):
    kind = kind.upper()
    return catalog == 'Gaia DR3' or kind.startswith(('E', 'ELL')) and not kind.startswith('EP')


def known_variables(center, period, evidence):
    found, failures = [], []
    ra0, dec0 = center['ra'], center['dec']
    for catalog, url, template, name_column, period_column in VARIABLE_CATALOGS:
        columns = ('ra', 'dec') if catalog == 'Gaia DR3' else ('RAJ2000', 'DEJ2000')
        try:
            rows = tap(evidence, f'variables-{catalog.lower().replace(" ", "-")}', url,
                       template.format(cone=cone(ra0, dec0, RADIUS_ARCSEC, *(f'g.{c}' if catalog == 'Gaia DR3' else c for c in columns))))
        except ArchiveError as exc:
            failures.append({'catalog': catalog, 'error': str(exc)})
            continue
        for row in rows:
            ra, dec, value = number(row.get(columns[0])), number(row.get(columns[1])), number(row.get(period_column))
            if ra is None or dec is None:
                continue
            kind = 'EB' if catalog == 'Gaia DR3' else row.get('Type', '')
            ratio = next((k for k in PERIOD_RATIOS if value and abs(value / (k * period) - 1) < .002), None)
            found.append({'catalog': catalog, 'name': (('Gaia DR3 ' if catalog == 'Gaia DR3' else '') + row.get(name_column, '')).strip(),
                          'type': kind, 'period_days': value, 'separation_arcsec': separation(ra, dec, ra0, dec0),
                          'period_ratio': ratio, 'binary': binary_type(catalog, kind), 'exoplanet': kind.upper().startswith('EP'),
                          'url': CATALOG_URLS[catalog]})
    found.sort(key=lambda v: (v['period_ratio'] is None, v['separation_arcsec']))
    return {'status': 'unavailable' if len(failures) == len(VARIABLE_CATALOGS) else 'partial' if failures else 'checked',
            'variables': found, 'failures': failures}


def match_star(stars, ra, dec, years, radius=2.):
    best = None
    for star in stars:
        sra, sdec = propagate(star, years)
        distance = separation(ra, dec, sra, sdec)
        if distance < radius and (best is None or distance < best[0]):
            best = (distance, star)
    return best[1] if best else None


def ztf_photometry(star, center, eph, neighbors, evidence):
    if center['dec'] < ZTF_MIN_DECLINATION:
        return {'status': 'not_evaluated', 'finding': 'Outside ZTF sky.', 'objects': []}
    if eph['covariance'] is None:
        return {'status': 'not_evaluated', 'finding': 'No timing uncertainty.', 'objects': []}
    # ZTF began in March 2018. Skip the download when no epoch since could be placed in transit.
    span = np.linspace(2458194.5, time.time() / 86400 + 2440587.5, 400)
    if not (3 * timing(eph, span)[2] < eph['duration'] / 2).any():
        return {'status': 'checked', 'finding': 'Timing too uncertain for ZTF.', 'objects': []}
    params = {'POS': f'CIRCLE {center["ra"]:.7f} {center["dec"]:.7f} {RADIUS_ARCSEC / 3600:.6f}', 'BANDNAME': 'g,r', 'FORMAT': 'csv',
              'BAD_CATFLAGS_MASK': '32768'}
    content = request_bytes(ZTF_URL, params=params, timeout=180, max_bytes=128 * 1024**2)
    text = content.decode('utf-8-sig')
    curves = {}
    for row in csv.DictReader(io.StringIO(text)):
        values = [number(row.get(k)) for k in ('hjd', 'mag', 'magerr', 'ra', 'dec')]
        if None in values or row.get('catflags') != '0':
            continue
        curves.setdefault((row['oid'], row.get('filtercode', '')), []).append(values)
    candidates = [s for s in neighbors['stars'] if s['could_cause']] if neighbors else []
    target = neighbors.get('target') if neighbors else None
    objects = []
    for (oid, band), rows in curves.items():
        data = np.asarray(rows)
        if len(data) < 30:
            continue
        ra, dec = float(np.median(data[:, 3])), float(np.median(data[:, 4]))
        years = float(np.median(data[:, 0]) - 2457389.0) / 365.25  # 2016.0 to the median ZTF epoch
        match = match_star(candidates, ra, dec, years)
        on_target = target is not None and separation(ra, dec, center['ra'], center['dec']) < 2
        if match is None and not on_target:
            continue
        median = float(np.median(data[:, 1]))
        item = {'oid': oid, 'filter': band, 'median_mag': median, 'gaia_source_id': match['source_id'] if match else target['source_id'],
                'target': bool(on_target and match is None), 'separation_arcsec': match['separation_arcsec'] if match else 0.}
        if median < ZTF_SATURATION_MAG:
            item.update(verdict='saturated', points=len(data))
        else:
            # ZTF HJD is UTC-based; TT − UTC is 69.184 s and the heliocentric to
            # barycentric difference is a few seconds, both far below a duration.
            bjd = data[:, 0] + 69.184 / 86400
            flux = 10 ** (-.4 * (data[:, 1] - median))
            item.update(fold(bjd, flux, eph, None if item['target'] else match['required_depth'],
                             flux_error=flux * (.4 * math.log(10)) * data[:, 2]))
            item['folded'] = phase_bins(bjd, 10 ** (-.4 * (data[:, 1] - median)), eph)
        objects.append(item)
    # Keep the light curves that were used; the full cone response is identified by its hash.
    used = {o['oid'] for o in objects}
    lines = text.splitlines()
    subset = '\n'.join([lines[0], *(line for line in lines[1:] if line.split(',', 1)[0] in used)]) + '\n'
    evidence.save('ztf-lightcurves.csv', subset.encode(), url=ZTF_URL, query=params, response_sha256=hashlib.sha256(content).hexdigest(),
                  response_bytes=len(content), selection='Rows of the ZTF objects matched to the target or to stars that could cause the signal')
    evaluated = [o for o in objects if o.get('verdict') not in ('insufficient', 'saturated')]
    finding = None
    if objects and not evaluated:
        usable = sum(o.get('usable', 0) for o in objects) / max(sum(o.get('points', 0) for o in objects), 1)
        finding = ('Too bright for ZTF.' if all(o['verdict'] == 'saturated' for o in objects) else
                   'Timing too uncertain for ZTF.' if usable < .25 else 'Too few ZTF points in transit.')
    elif not objects:
        finding = 'No ZTF data.'
    return {'status': 'checked', 'objects': objects, 'query': params, 'finding': finding}


def phase_bins(bjd, flux, eph, bins=40):
    """Binned flux within three durations of mid-transit, for the evidence figure."""
    _, offset, sigma = timing(eph, bjd)
    keep = (3 * sigma < eph['duration'] / 2) & (np.abs(offset) < 3 * eph['duration'])
    if keep.sum() < 10:
        return None
    edges = np.linspace(-3 * eph['duration'], 3 * eph['duration'], bins + 1)
    index = np.digitize(offset[keep], edges) - 1
    baseline = float(np.median(flux[keep & (np.abs(offset) > eph['duration'])])) if (keep & (np.abs(offset) > eph['duration'])).any() else 1.
    values = [(float((edges[i] + edges[i + 1]) / 2 * 24), float(np.mean(flux[keep][index == i]) / baseline), int((index == i).sum()))
              for i in range(bins) if (index == i).any()]
    return {'hours': [v[0] for v in values], 'flux': [v[1] for v in values], 'count': [v[2] for v in values]}


def rubin_photometry(center, eph, neighbors, directory):
    if not os.environ.get('RSP_TOKEN'):
        return {'status': 'not_evaluated', 'finding': 'Not configured.', 'objects': []}
    if eph['covariance'] is None:
        return {'status': 'not_evaluated', 'finding': 'No timing uncertainty.', 'objects': []}
    from ..rubin.adapter import RubinArchive
    from ..rubin.science import prepare, TIME_OFFSET
    archive = RubinArchive(directory / 'archive-evidence' / 'rubin')
    query = f"SELECT TOP 101 objectId,coord_ra,coord_dec FROM dp2.Object WHERE {cone(center['ra'], center['dec'], RADIUS_ARCSEC, 'coord_ra', 'coord_dec')}"
    rows, record = archive.query(query, maxrec=102)
    if not len(rows):
        # DP2's single-visit footprint is larger than its coadd footprint. This
        # bounded inventory is not forced photometry or a no-transit test.
        source_query = (f"SELECT TOP 101 sourceId,ra,dec,visit,band,psfFlux,psfFluxErr FROM dp2.Source WHERE "
                        f"{cone(center['ra'], center['dec'], RADIUS_ARCSEC, 'ra', 'dec')}")
        detected, source_record = archive.query(source_query, maxrec=102)
        return {'status': 'not_evaluated',
                'finding': ('No coadd Object rows; single-visit Source detections need association and quality checks.' if len(detected)
                            else 'No coadd Object rows or detected Source rows; forced-photometry coverage remains unresolved.'),
                'objects': [], 'query': record,
                'source_only_coverage': {'status': 'detections_found' if len(detected) else 'no_detections',
                                         'rows': len(detected), 'truncated': len(detected) >= 101, 'query': source_record,
                                         'transit_test': 'not_evaluated'}}
    candidates = [s for s in neighbors['stars'] if s['could_cause']] if neighbors else []
    matched = []
    for row in rows:
        star = match_star(candidates, float(row['coord_ra']), float(row['coord_dec']), 9.)
        if star:
            matched.append((star['separation_arcsec'], str(int(row['objectId'])), star,
                            {'ra': float(row['coord_ra']), 'dec': float(row['coord_dec'])}))
    schema = archive.schema() if matched else None
    objects = []
    for _, object_id, star, coordinate in sorted(matched)[:RUBIN_OBJECTS]:
        source = {'object_id': object_id}
        points, details = archive.lightcurve(source, schema)
        curve = prepare(points, {'quality_columns': details['quality_columns'], 'source': coordinate})
        for band in sorted(set(curve.band)):
            keep = curve.band == band
            if keep.sum() < 30:
                continue
            objects.append({'object_id': object_id, 'filter': band, 'gaia_source_id': star['source_id'],
                            'separation_arcsec': star['separation_arcsec'],
                            'time_conversion': curve.metadata['time_conversion'], 'quality_rejections': curve.metadata['rejections'],
                            **fold(curve.time[keep] + TIME_OFFSET, curve.flux[keep], eph, star['required_depth'],
                                   exposure_days=curve.exposure[keep] / 86400, flux_error=curve.error[keep])})
    return {'status': 'checked', 'objects': objects, 'query': record, 'release': 'dp2'}


def lco_frames(center, eph, evidence):
    from datetime import datetime, timezone
    from ..lco import api_json
    from ..lco_credentials import page_size
    from astropy import units as u
    from astropy.coordinates import EarthLocation, SkyCoord
    from astropy.time import Time
    size = page_size()
    params = {'covers': f'POINT({center["ra"]:.6f} {center["dec"]:.6f})', 'reduction_level': 91, 'configuration_type': 'EXPOSE',
              'public': 'true', 'limit': size}

    def load():
        frames = []
        for page in range(LCO_PAGES):
            data = api_json(params={**params, 'offset': page * size}, timeout=(5, 45))
            results = data.get('results', [])
            # Signed download links expire and are not evidence; keep the frame identity.
            frames += [{k: r.get(k) for k in ('id', 'basename', 'observation_date', 'observation_day', 'exposure_time', 'site_id',
                                              'telescope_id', 'instrument_id', 'primary_optical_element', 'target_name', 'proposal_id',
                                              'request_id', 'public_date', 'reduction_level', 'configuration_type')} for r in results]
            if len(results) < size:
                return {'frames': frames, 'truncated': False}
        return {'frames': frames, 'truncated': True}
    key = f'lco-covers-v1-{center["ra"]:.5f}-{center["dec"]:.5f}'
    listing = cached_json(key, 86400, load)
    content = json.dumps(listing, sort_keys=True, separators=(',', ':')).encode()
    evidence.save('lco-frames.json', content, url='https://archive-api.lco.global/frames/', query=params)
    now = datetime.now(timezone.utc)
    frames = [f for f in listing['frames'] if f.get('reduction_level') == 91 and f.get('configuration_type') == 'EXPOSE'
              and f.get('observation_date') and number(f.get('exposure_time'))
              and datetime.fromisoformat(f['public_date'].replace('Z', '+00:00')) <= now]
    value = {'status': 'checked', 'frames': len(frames), 'truncated': listing['truncated'], 'nights': [],
             'archive': f'https://archive.lco.global/?covers=POINT({center["ra"]:.6f}%20{center["dec"]:.6f})'}
    if not frames:
        return value
    starts = Time([f['observation_date'].replace('Z', '') for f in frames], format='isot', scale='utc',
                  location=EarthLocation.from_geocentric(0, 0, 0, unit=u.m))
    exposure = np.array([float(f['exposure_time']) for f in frames]) / 86400
    middle = starts + exposure / 2 * u.day
    bjd = (middle.tdb + middle.light_travel_time(SkyCoord(center['ra'] * u.deg, center['dec'] * u.deg))).jd
    cycles, offset, sigma = timing(eph, bjd)
    half = eph['duration'] / 2
    groups = {}
    for index, frame in enumerate(frames):
        key = (frame['observation_day'], frame['site_id'], frame['telescope_id'], frame['instrument_id'], frame['primary_optical_element'], frame['target_name'])
        groups.setdefault(key, []).append(index)
    for (night, site, telescope, instrument, band, target), members in groups.items():
        members = np.asarray(members)
        reliable = bool(np.all(3 * sigma[members] < half))
        inside = np.abs(offset[members]) < half + exposure[members] / 2
        if not inside.any():
            continue
        before = (offset[members] < -half - 3 * sigma[members]).sum()
        after = (offset[members] > half + 3 * sigma[members]).sum()
        cycle = int(np.median(cycles[members][inside]))
        mid = eph['epoch'] + cycle * eph['period']
        value['nights'].append({'night': night, 'site': site, 'telescope': telescope, 'instrument': instrument, 'filter': band,
                                'object': target, 'frames': int(len(members)), 'in_transit': int(inside.sum()),
                                'before': int(before), 'after': int(after), 'timing_reliable': reliable,
                                'predicted_mid_bjd_tdb': mid, 'timing_sigma_minutes': float(np.median(sigma[members])) * 1440 if np.isfinite(sigma[members]).all() else None,
                                'first': frames[int(members[0])]['observation_date'], 'last': frames[int(members[-1])]['observation_date']})
    value['nights'].sort(key=lambda n: n['night'], reverse=True)
    return value


def verdict(objects, source_id):
    found = [o['verdict'] for o in objects if o.get('gaia_source_id') == source_id and o.get('verdict') in ('eclipse', 'cleared', 'inconclusive')]
    return 'eclipse' if 'eclipse' in found else 'cleared' if 'cleared' in found else 'inconclusive' if found else None


def ruled_out(star, center, offsets):
    """True when every measured source position lies over 3σ from this star at that sector's epoch."""
    if not offsets or any(o.get('epoch_btjd') is None for o in offsets):
        return False
    for offset in offsets:
        years = (offset['epoch_btjd'] - GAIA_EPOCH_BTJD) / 365.25
        east, north = offset_arcsec(*propagate(star, years), *propagate(center, years))
        if math.hypot(east - offset['east_arcsec'], north - offset['north_arcsec']) <= 3 * offset['sigma_arcsec']:
            return False
    return True


def plural(count, word):
    return f'{int(count)} {word}{"" if count == 1 else "s"}'


def rows(report, source_offsets=()):
    output = []
    nearby, ztf, rubin = report.get('nearby', {}), report.get('ztf', {}), report.get('rubin', {})
    if nearby.get('status') == 'unavailable':
        output.append({'key': 'nearby', 'label': 'Nearby stars', 'status': 'unavailable', 'finding': nearby['finding']})
    elif nearby and (nearby.get('depth') is None or nearby.get('target_mag') is None):
        output.append({'key': 'nearby', 'label': 'Nearby stars', 'status': 'not_evaluated', 'finding': 'Depth or brightness unknown.'})
    elif nearby:
        photometry = [*ztf.get('objects', []), *rubin.get('objects', [])]
        causes = [s for s in nearby['stars'] if s['could_cause']]
        for star in causes:
            star['photometry'] = verdict(photometry, star['source_id'])
            star['centroid'] = 'excluded' if ruled_out(star, nearby['center'], source_offsets) else None
        eclipsing = [s for s in causes if s['photometry'] == 'eclipse']
        cleared = [s for s in causes if s['photometry'] == 'cleared' or s['centroid']]
        if eclipsing:
            star = eclipsing[0]
            survey = 'ZTF' if verdict(ztf.get('objects', []), star['source_id']) == 'eclipse' else 'Rubin'
            status, finding = 'concern', f'Gaia DR3 {star["source_id"]} ({star["separation_arcsec"]:.0f}″) dims in transit ({survey}).'
        elif not causes:
            status, finding = 'clear', 'No nearby star bright enough.'
        elif len(cleared) == len(causes):
            status, finding = 'clear', f'{plural(len(causes), "possible source")}, all cleared.'
        else:
            status = 'not_evaluated'
            finding = f'{plural(len(causes), "possible source")}, {len(cleared)} cleared.'
            inside = [s for s in causes if s['separation_arcsec'] < TESS_PIXEL_ARCSEC and s not in cleared]
            if inside:
                finding += f' {len(inside)} within 1 TESS pixel.'
            if ztf.get('finding') and ztf.get('status') == 'checked':
                finding += ' ' + ztf['finding']
        if nearby.get('blended'):
            finding = f'Blend of {len(nearby["blended"])} Gaia stars within 2″. ' + finding
            status = 'concern' if status == 'concern' else 'not_evaluated'
        if nearby['status'] == 'truncated':
            finding += ' Gaia list truncated.'
        ruwe = (nearby.get('target') or {}).get('ruwe')
        if ruwe is not None and ruwe > 1.4:
            finding += f' RUWE {ruwe:.1f}.'
        output.append({'key': 'nearby', 'label': 'Nearby stars', 'status': status, 'finding': finding})
    variables = report.get('variables', {})
    if variables.get('status') == 'unavailable':
        output.append({'key': 'variables', 'label': 'Variable stars', 'status': 'unavailable', 'finding': variables.get('finding', 'Catalogs unavailable.')})
    elif variables:
        matches = [v for v in variables['variables'] if v['period_ratio'] is not None and not v['exoplanet']]
        planet = next((v for v in variables['variables'] if v['period_ratio'] == 1 and v['exoplanet']), None)
        if matches:
            match = matches[0]
            ratio = {1 / 3: '1/3×', 1 / 2: '1/2×', 1: 'same', 2: '2×', 3: '3×'}[match['period_ratio']]
            kind = 'eclipsing binary' if match['binary'] else 'variable'
            status, finding = 'concern', f'{match["catalog"]} {kind} {match["name"]} at {match["separation_arcsec"]:.0f}″, {ratio} period.'
        elif planet:
            status, finding = 'known', f'Known planet {planet["name"]} at {planet["separation_arcsec"]:.0f}″ ({planet["catalog"]}).'
        else:
            status, finding = 'clear', 'None at this period.'
        if variables['failures']:
            finding += ' ' + ', '.join(f['catalog'] for f in variables['failures']) + ' unavailable.'
            status = status if status == 'concern' else 'unavailable'
        output.append({'key': 'variables', 'label': 'Variable stars', 'status': status, 'finding': finding})
    lco = report.get('lco', {})
    if lco.get('status') == 'checked':
        nights = lco['nights']
        reliable = [n for n in nights if n['timing_reliable']]
        if reliable:
            baseline = sum(1 for n in reliable if n['before'] and n['after'])
            status = 'available'
            finding = (f'{plural(sum(n["in_transit"] for n in reliable), "frame")} in transit on {plural(len(reliable), "night")}'
                       + (f', {baseline} with baseline.' if baseline else '.'))
        elif nights:
            status, finding = 'not_evaluated', f'{plural(len(nights), "night")} may overlap; timing too uncertain.'
        else:
            status = 'none'
            finding = f'None in transit ({int(lco["frames"])} cover the star).' if lco['frames'] else 'None cover the star.'
        if lco['truncated']:
            finding += ' List truncated.'
        output.append({'key': 'lco', 'label': 'LCO frames', 'status': status, 'finding': finding})
    elif lco:
        output.append({'key': 'lco', 'label': 'LCO frames', 'status': lco['status'], 'finding': lco.get('finding', 'LCO archive unavailable.')})
    return output


def run(directory, result, candidate, progress, previous=None, source_offsets=()):
    """All archive checks; a completed part of an earlier attempt is reused."""
    from .reports import json_numbers
    evidence = Evidence(directory)
    star = result.get('star', {})
    eph = ephemeris(result, candidate)
    seed = result.get('candidate_source') or {}
    depth_ppm = candidate.get('depth_ppm') if (candidate.get('depth_ppm') or 0) > 0 else seed.get('depth_ppm')
    report = {'version': VERSION, 'policy': POLICY, 'checked_at': time.time(), 'ephemeris': eph,
              'depth_ppm': depth_ppm, 'depth_source': 'measured' if depth_ppm == candidate.get('depth_ppm') else 'published',
              'input_keys': {}, 'stage_checked_at': {}}
    checkpoint = directory / 'archive-checkpoint.json'
    if checkpoint.exists() and not previous:
        previous = json.loads(checkpoint.read_text())
    previous = previous or {}
    if previous.get('version') == VERSION:
        evidence.files = [f for f in previous.get('evidence', []) if (directory / f['file']).exists()]
    if any(star.get(k) is None for k in ('ra', 'dec')):
        report.update({name: {'status': 'unavailable', 'finding': 'No coordinates.'} for name in ('nearby', 'variables', 'lco')})
        report['rows'] = rows(report, source_offsets)
        return report

    def attempt(name, label, operation):
        # Photometry and exposure selection depend on the full ephemeris, not
        # just the host. Save no credential material, including token hashes.
        inputs = {'version': VERSION, 'star': star, 'depth_ppm': depth_ppm}
        if name != 'nearby':
            inputs['center'] = center
        if name == 'variables':
            inputs['period'] = eph['period']
        elif name != 'nearby':
            inputs['ephemeris'] = eph
            neighbors = report.get('nearby') if name != 'lco' else None
            if neighbors:
                neighbors = {**neighbors, 'stars': [{k: v for k, v in star.items() if k not in ('photometry', 'centroid')}
                                                    for star in neighbors.get('stars', [])]}
            inputs['neighbors'] = neighbors
        if name == 'rubin':
            inputs['credential_available'] = bool(os.environ.get('RSP_TOKEN'))
            inputs['access_allowed'] = result.get('archive_access', {}).get('rubin_allowed', True)
        key = hashlib.sha256(json.dumps(inputs, sort_keys=True, allow_nan=False).encode()).hexdigest()
        report['input_keys'][name] = key
        earlier = previous.get(name) if previous.get('version') == VERSION else None
        checked = previous.get('stage_checked_at', {}).get(name, previous.get('checked_at', 0))
        fresh = time.time() - checked < 86400
        if (earlier and earlier.get('status') != 'unavailable' and not earlier.get('failures')
                and not earlier.get('truncated') and earlier.get('status') != 'truncated'
                and fresh and previous.get('input_keys', {}).get(name) == key):
            report[name] = earlier
            report['stage_checked_at'][name] = checked
            return
        try:
            report[name] = json_numbers(operation())
        except (ArchiveError, ValueError, OSError, KeyError) as exc:
            logging.info('Archive check %s unavailable: %s', name, exc)
            report[name] = {'status': 'unavailable', 'finding': f'{label} unavailable.', 'error': str(exc)[:300]}
        except Exception:
            logging.exception('Archive check %s failed', name)
            report[name] = {'status': 'unavailable', 'finding': f'{label} failed.'}
        report['stage_checked_at'][name] = time.time()
        report['evidence'] = evidence.files
        from .archive import atomic_json
        atomic_json(checkpoint, report)

    depth = depth_ppm / 1e6 if depth_ppm else None
    progress(70, 'Checking nearby stars', 'archives')
    attempt('nearby', 'Gaia DR3', lambda: nearby_stars(star, depth, evidence))
    nearby = report['nearby'] if report['nearby'].get('status') != 'unavailable' else None
    center = nearby['center'] if nearby else {'ra': star['ra'], 'dec': star['dec']}
    attempt('variables', 'Catalogs', lambda: known_variables(center, eph['period'], evidence))
    progress(74, 'Checking ZTF photometry', 'archives')
    attempt('ztf', 'ZTF', lambda: ztf_photometry(star, center, eph, nearby, evidence))
    progress(78, 'Checking Rubin photometry', 'archives')
    allowed = result.get('archive_access', {}).get('rubin_allowed', True)
    attempt('rubin', 'Rubin', lambda: rubin_photometry(center, eph, nearby, directory) if allowed else
            {'status': 'not_evaluated', 'objects': [], 'finding': 'Requires a private investigation owned by the authorized Rubin account.'})
    progress(81, 'Searching the LCO archive', 'archives')
    attempt('lco', 'LCO archive', lambda: lco_frames(center, eph, evidence))
    report['evidence'] = evidence.files
    report['rows'] = rows(report, source_offsets)
    from .archive import atomic_json
    atomic_json(checkpoint, report)
    try:
        report['figure'] = draw(directory, result['tic'], candidate['rank'], report)
    except Exception:
        logging.exception('Archive evidence figure failed')
    return report


def draw(directory, tic, rank, report):
    """Folded ZTF and Rubin photometry of the stars that could cause the signal."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    panels = []
    causes = {s['source_id']: s for s in (report.get('nearby') or {}).get('stars', []) if s.get('could_cause')}
    for survey in ('ztf', 'rubin'):
        for item in (report.get(survey) or {}).get('objects', []):
            if item.get('folded') and (item['gaia_source_id'] in causes or item.get('target')):
                panels.append((survey.upper() if survey == 'ztf' else 'Rubin', item))
    panels.sort(key=lambda p: (not p[1].get('target'), {'eclipse': 0, 'inconclusive': 1, 'cleared': 2}.get(p[1].get('verdict'), 3), p[1]['separation_arcsec']))
    panels = panels[:6]
    if not panels:
        return None
    figure, axes = plt.subplots(len(panels), 1, figsize=(7, 1.9 * len(panels) + .6), sharex=True, squeeze=False)
    duration = report['ephemeris']['duration'] * 24
    for axis, (survey, item) in zip(axes[:, 0], panels):
        folded = item['folded']
        axis.axvspan(-duration / 2, duration / 2, color='#e7efe9', zorder=0)
        axis.plot(folded['hours'], folded['flux'], 'o', ms=3.5, color='#2f6b4f')
        if item.get('required_depth') and item['required_depth'] <= 1:
            axis.axhline(1 - item['required_depth'], color='#b3533f', ls='--', lw=1)
        name = 'Target' if item.get('target') else f'Gaia DR3 {item["gaia_source_id"]} · {item["separation_arcsec"]:.0f}″'
        axis.set_title(f'{name} · {survey} {item["filter"]} · {item.get("verdict", "")}', fontsize=8, loc='left')
        axis.tick_params(labelsize=7)
        axis.set_ylabel('Relative flux', fontsize=7)
    axes[-1, 0].set_xlabel('Hours from mid-transit · dashed: depth needed', fontsize=7)
    figure.tight_layout()
    path = directory / f'figure-{tic}-neighbors-{rank}.png'
    figure.savefig(path, dpi=150)
    plt.close(figure)
    return {'file': path.name, 'label': 'Nearby stars', 'package': 'Exoplanet World archive checks',
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def compact(report, limit=20):
    """The part of the archive checks shown with the investigation; the full record stays on disk."""
    if not report or 'version' not in report:
        return {'rows': (report or {}).get('rows', [])}
    nearby = report.get('nearby') or {}
    stars = [s for s in nearby.get('stars', []) if s.get('could_cause')] if nearby.get('status') != 'unavailable' else []
    photometry = [*(report.get('ztf') or {}).get('objects', []), *(report.get('rubin') or {}).get('objects', [])]
    def survey(name):
        part = report.get(name) or {}
        objects = [o for o in part.get('objects', []) if o.get('verdict') not in (None, 'insufficient')]
        return {'status': part.get('status'), 'finding': part.get('finding') or (
            plural(len(objects), 'light curve') if part.get('status') == 'checked' else None)}
    variables = (report.get('variables') or {}).get('variables', [])
    return {'version': report['version'], 'rows': report.get('rows', []), 'figure': report.get('figure'),
            'radius_arcsec': RADIUS_ARCSEC, 'ephemeris_source': report['ephemeris']['source'], 'depth_ppm': report.get('depth_ppm'),
            'target': nearby.get('target'), 'blended': nearby.get('blended', []), 'stars_total': len(stars),
            'stars': [{k: s.get(k) for k in ('source_id', 'separation_arcsec', 'rp', 'g', 'band', 'required_depth')}
                      | {'photometry': verdict(photometry, s['source_id']), 'centroid': s.get('centroid')} for s in stars[:limit]],
            'variables_total': len(variables),
            'variables': [{k: v.get(k) for k in ('catalog', 'name', 'type', 'period_days', 'separation_arcsec', 'period_ratio', 'binary', 'exoplanet', 'url')}
                          for v in variables[:limit]],
            'ztf': survey('ztf'), 'rubin': survey('rubin'),
            'lco': {k: (report.get('lco') or {}).get(k) for k in ('status', 'frames', 'truncated', 'archive')}
                   | {'finding': next((r['finding'] for r in report.get('rows', []) if r['key'] == 'lco'), None),
                      'nights': (report.get('lco') or {}).get('nights', [])[:limit]}}
