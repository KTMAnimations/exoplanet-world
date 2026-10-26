from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
import zipfile

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS

from .archive import ArchiveError, request_bytes, atomic_json, cached_json
from .science import finite
from .source_attribution import localize, evaluate_source_attribution


def gaia_neighbors(star):
    ra, dec = float(star['ra']), float(star['dec'])
    if not np.isfinite(ra) or not np.isfinite(dec) or not 0 <= ra < 360 or not -90 <= dec <= 90:
        raise ArchiveError('Invalid target coordinates for source attribution.')
    query = ('SELECT TOP 501 source_id,ra,dec,pmra,pmdec,ref_epoch,phot_g_mean_mag,phot_bp_mean_mag,phot_rp_mean_mag '
             'FROM gaiadr3.gaia_source WHERE 1=CONTAINS(POINT(\'ICRS\',ra,dec),'
             f'CIRCLE(\'ICRS\',{ra:.10f},{dec:.10f},0.05))')
    def load():
        url, content = gaia_query(query, timeout=45, max_bytes=2 * 1024**2)
        reader = csv.DictReader(io.StringIO(content.decode('utf-8-sig')))
        if not {'source_id', 'ra', 'dec'}.issubset(reader.fieldnames or []):
            raise ArchiveError('Gaia returned an unexpected source table.')
        rows = []
        for row in reader:
            item = {'source_id': row['source_id']}
            for name in ('ra', 'dec', 'pmra', 'pmdec', 'ref_epoch', 'phot_g_mean_mag', 'phot_bp_mean_mag', 'phot_rp_mean_mag'):
                try:
                    item[name] = finite(row.get(name, ''))
                except (ValueError, TypeError):
                    item[name] = None
            if item['ra'] is not None and item['dec'] is not None:
                rows.append(item)
        return {'rows': rows, 'status': 'checked' if len(rows) < 501 else 'truncated', 'query': query, 'url': url,
                'sha256': hashlib.sha256(content).hexdigest(), 'raw_csv': content.decode('utf-8-sig'), 'release': 'Gaia DR3', 'radius_arcsec': 180}
    return cached_json(f'gaia-source-v1-{ra:.7f}-{dec:.7f}', 30 * 86400, load)


GAIA_TAP = ('https://gea.esac.esa.int/tap-server/tap/sync', 'https://gaia.ari.uni-heidelberg.de/tap/sync')


def gaia_query(query, *, timeout=45, max_bytes=2 * 1024**2):
    """ESA's Gaia archive, then the ARI Heidelberg mirror of the same DR3 tables."""
    failure = None
    for url in GAIA_TAP:
        try:
            return url, request_bytes(url, data={'REQUEST': 'doQuery', 'LANG': 'ADQL', 'FORMAT': 'csv', 'QUERY': query},
                                      timeout=timeout, max_bytes=max_bytes)
        except ArchiveError as exc:
            failure = exc
    raise failure


def gaia_identity(star):
    """Resolve only a one-to-one official DR2/DR3 neighborhood association.

    The ESA neighborhood may contain several possible counterparts; neither
    equal numeric IDs nor nearest angular distance resolves those ambiguities.
    https://gaia.aip.de/metadata/gaiadr3/dr2_neighbourhood/
    """
    explicit = star.get('gaia_dr3_id')
    if star.get('gaia_release') in {'Gaia DR3', 'Gaia EDR3'}:
        explicit = star.get('gaia_id') or explicit
    if explicit:
        return {'status': 'declared', 'gaia_dr3_id': str(explicit), 'method': 'Explicit DR3/EDR3 source identifier'}
    source_id = str(star.get('gaia_id') or '')
    if star.get('gaia_release') != 'Gaia DR2' or not source_id.isdigit():
        return {'status': 'unresolved', 'reason': 'No declared DR2 or DR3 source identity'}
    def load():
        evidence = []
        def query(column, identifier):
            adql = ('SELECT TOP 21 dr2_source_id,dr3_source_id,angular_distance,magnitude_difference,proper_motion_propagation '
                    f'FROM gaiadr3.dr2_neighbourhood WHERE {column}={identifier}')
            url, raw = gaia_query(adql, timeout=30, max_bytes=128*1024)
            reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))
            if not {'dr2_source_id','dr3_source_id'}.issubset(reader.fieldnames or []):
                raise ArchiveError('Gaia returned an unexpected DR2/DR3 association table')
            rows = list(reader)
            evidence.append({'query':adql, 'url':url, 'sha256':hashlib.sha256(raw).hexdigest(), 'raw_csv':raw.decode('utf-8-sig'), 'rows':rows})
            return rows
        first = query('dr2_source_id', source_id)
        ids = {row['dr3_source_id'].strip() for row in first}
        value = {'status':'unresolved','dr2_source_id':source_id,'evidence':evidence,
                 'method':'Bidirectionally unique association in official gaiadr3.dr2_neighbourhood; not nearest-neighbor matching'}
        if len(first) != 1 or len(ids) != 1 or not next(iter(ids)).isdigit():
            return {**value, 'reason':'Missing or ambiguous DR2-to-DR3 neighborhood association'}
        dr3_id = next(iter(ids))
        try:
            reverse = query('dr3_source_id', dr3_id)
        except (ArchiveError, ValueError, KeyError, OSError) as exc:
            return {**value, 'reason':'Reverse association lookup unavailable: '+str(exc)}
        if len(reverse) != 1 or str(reverse[0]['dr2_source_id']).strip() != source_id:
            return {**value, 'reason':'DR3 counterpart has missing or multiple DR2 associations'}
        return {**value,'status':'matched','gaia_dr3_id':dr3_id,'identity_scope':'Unique official cross-release neighborhood association; image localization and unresolved blends remain independent checks'}
    try:
        return cached_json(f'gaia-dr2-dr3-v1-{source_id}', 30 * 86400, load)
    except (ArchiveError, ValueError, KeyError, OSError) as exc:
        return {'status':'unresolved','dr2_source_id':source_id,'reason':'Gaia cross-release lookup unavailable: '+str(exc)}


def pixel_review(result, rank, sector, *, directory=None, neighbors=None):
    star = result.get('star') or {}
    if star.get('ra') is None or star.get('dec') is None:
        raise ArchiveError('TIC coordinates are unavailable. Retry the target lookup first.')
    candidate = next((c for c in result['candidates'] if c['rank'] == rank), None)
    if not candidate or sector not in [p['sector'] for p in result['products']]:
        raise ArchiveError('Select a candidate and one of its observed sectors.')
    params = {'ra': star['ra'], 'dec': star['dec'], 'x': 9, 'y': 9, 'units': 'px', 'sector': sector}
    saved = Path(directory) / f'pixels-{result["tic"]}-{sector}.fits' if directory is not None else None
    if saved is not None and saved.exists():
        data = saved.read_bytes()
    else:
        content = request_bytes('https://mast.stsci.edu/tesscut/api/v0.1/astrocut', params=params, max_bytes=48 * 1024**2, timeout=120)
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                members = [m for m in archive.infolist() if m.filename.lower().endswith('.fits')]
                if len(members) != 1 or members[0].file_size > 80 * 1024**2:
                    raise ArchiveError('TESScut did not return one bounded pixel cutout for this sector.')
                data = archive.read(members[0])
        except (zipfile.BadZipFile, OSError) as exc:
            raise ArchiveError('TESScut returned an invalid pixel archive.') from exc
    try:
        with fits.open(io.BytesIO(data), memmap=False) as hdus:
            header, table = hdus[1].header, hdus[1].data
            if header.get('TIMESYS', hdus[0].header.get('TIMESYS')) != 'TDB':
                raise ArchiveError('TESScut returned an unsupported time system.')
            if int(header.get('SECTOR', hdus[0].header.get('SECTOR', sector))) != sector:
                raise ArchiveError('TESScut returned a different sector.')
            time = np.asarray(table['TIME'], dtype=float) + header.get('BJDREFI', 2457000) + header.get('BJDREFF', 0) - 2457000
            cube = np.asarray(table['FLUX'], dtype=float)
            if cube.ndim != 3 or cube.shape[1:] != (9, 9):
                raise ArchiveError('TESScut returned an unexpected cutout shape.')
            valid = np.isfinite(time) & (np.asarray(table['QUALITY']) == 0)
            # Remove invalid times before converting orbital cycles to integers.
            time, cube, valid = time[np.isfinite(time)], cube[np.isfinite(time)], valid[np.isfinite(time)]
            summary = localize(time, cube, valid, candidate, result['candidates'])
            try:
                wcs = WCS(hdus[2].header)
                target = [finite(v) for v in wcs.world_to_pixel_values(star['ra'], star['dec'])]
                if len(target) != 2 or any(v is None for v in target):
                    target = None
            except (ValueError, KeyError, IndexError):
                wcs, target = None, None
            source_rows = []
            for neighbor in neighbors or []:
                row = dict(neighbor)
                # Propagate Gaia proper motion to this sector; parallax and
                # radial perspective acceleration remain outside this screen.
                year = 2000. + (float(np.median(time)) + 2457000 - 2451545) / 365.25
                years = year - (row.get('ref_epoch') or 2016.)
                ra, dec = row['ra'], row['dec']
                if row.get('pmra') is not None and row.get('pmdec') is not None:
                    ra += row['pmra'] * years / (3.6e6 * max(.001, np.cos(np.deg2rad(dec))))
                    dec += row['pmdec'] * years / 3.6e6
                row['pixel'] = [finite(v) for v in wcs.world_to_pixel_values(ra, dec)] if wcs else None
                # TIC's GAIA field is DR2. Identical integer IDs across releases
                # are not a crossmatch; only explicitly declared DR3 identity
                # can suppress a neighbor as the target in a DR3 cone search.
                dr3_id = star.get('gaia_dr3_id')
                if star.get('gaia_release') in {'Gaia DR3', 'Gaia EDR3'}:
                    dr3_id = star.get('gaia_id') or dr3_id
                row['is_target'] = bool(dr3_id and str(row['source_id']) == str(dr3_id))
                row['target_identity_policy'] = 'Explicit DR3/EDR3 ID or retained bidirectionally unique official DR2/DR3 association'
                if row['is_target'] and row['pixel'] is not None:
                    target = row['pixel']
                source_rows.append(row)
            # Coordinate proximity and a Gaia DR2 ID cannot establish DR3
            # identity in a crowded TESS pixel.
            summary['source_attribution'] = evaluate_source_attribution(summary, target, source_rows)
            from .source_models import fit_source_templates
            summary['source_attribution']['template_fit'] = fit_source_templates(summary, target, source_rows)
            center = summary['centroid']
            summary.update(rank=rank, sector=sector, target=target,
                           offset_pixels=float(np.linalg.norm(center - target)) if center is not None and target is not None else None,
                           sha256=hashlib.sha256(data).hexdigest(), source='https://mast.stsci.edu/tesscut/', query=params,
                           method='Per-event local out-minus-in difference images; event bootstrap localization and shifted-phase controls',
                           wcs_header=hdus[2].header.tostring(),
                           target_position_policy='Matched Gaia DR3 position propagated with proper motion to sector epoch when available; otherwise TIC position with unknown epoch')
            summary['snr'] = np.divide(summary['difference'], summary['uncertainty'], out=np.zeros((9, 9)), where=summary['uncertainty'] > 0)
            from .reports import json_numbers
            summary = json_numbers(summary)
            if saved is not None:
                if not saved.exists():
                    saved.write_bytes(data)
                summary['pixel_file'] = saved.name
            return summary
    except (OSError, KeyError, IndexError, ValueError) as exc:
        raise ArchiveError('TESScut could not provide usable source evidence: ' + str(exc)) from exc


def run_source_checks(directory, result):
    from .timing_refinement import selected_candidates
    from .catalog_policy import followup_eligible, evaluate_ephemeris_match
    from .novelty import assess_novelty, published_catalogs
    from .archive import exofop_catalogs
    from .cadence import read_curve
    from .validation import fit_physical_transit, source_aware_validation
    star = dict(result.get('star') or {})
    eligible = [c for c in selected_candidates(result['candidates']) if followup_eligible(c)]
    eligible_ranks = {c['rank'] for c in eligible}
    if not eligible:
        result['source_checks'] = {'version': 'source-checks-1', 'status': 'not_requested', 'signals': [], 'reason': 'No eligible unresolved signals'}
        return result['source_checks']
    identity = dict(gaia_identity(star))
    retained_identity = []
    for index, item in enumerate(identity.get('evidence', [])):
        item = dict(item)
        raw = item.pop('raw_csv', None)
        if raw:
            filename = f'gaia-{result["tic"]}-identity-{index}.csv'
            (Path(directory) / filename).write_text(raw)
            item['file'] = filename
        retained_identity.append(item)
    identity['evidence'] = retained_identity
    if identity.get('gaia_dr3_id'):
        star['gaia_dr3_id'] = identity['gaia_dr3_id']
        result['star'] = star
    try:
        gaia = dict(gaia_neighbors(star))
        raw = gaia.pop('raw_csv', None)
        if raw is not None:
            (Path(directory) / f'gaia-{result["tic"]}.csv').write_text(raw)
    except (ArchiveError, ValueError, TypeError, KeyError) as exc:
        gaia = {'status': 'unavailable', 'rows': [], 'reason': str(exc)}
    result['source_checks'] = {'version': 'source-checks-1', 'gaia': gaia, 'gaia_identity': identity, 'signals': []}
    # Nearby ephemerides need positional catalog records, not just period matches
    # to the host. Missing catalogs remain explicitly incomplete.
    published, pub_checks = published_catalogs()
    toi, toi_checks = exofop_catalogs()
    nearby = []
    if star.get('ra') is not None and star.get('dec') is not None:
        for signal in published + toi:
            if signal.get('ra') is None or signal.get('dec') is None or signal.get('tic') == result['tic']:
                continue
            delta_ra = (float(signal['ra']) - float(star['ra']) + 180) % 360 - 180
            separation = 3600 * np.hypot(delta_ra * np.cos(np.deg2rad(star['dec'])), float(signal['dec']) - float(star['dec']))
            if separation <= 180:
                nearby.append({**signal, 'separation_arcsec': float(separation)})
    try:
        retained = read_curve(directory, result['tic'])
    except (ValueError, OSError):
        retained = None
    for candidate in result['candidates']:
        candidate['novelty'] = assess_novelty(candidate, result.get('known', {}))
        if candidate['rank'] not in eligible_ranks:
            continue
        from .reports import lane_data
        physical_data = lane_data(Path(directory), result, candidate, retained) if retained is not None else None
        checks = []
        observed = physical_data['time_btjd'] + 2457000 if physical_data is not None else None
        ephemerides = [m for s in nearby if (m := evaluate_ephemeris_match(candidate, s, observed)) is not None]
        source_sectors = sorted(set(int(s) for s in physical_data['sector'])) if physical_data is not None else sorted({int(p['sector']) for p in result['products']})
        for sector in source_sectors[:3]:
            try:
                review = pixel_review(result, candidate['rank'], sector, directory=directory, neighbors=gaia['rows'])
                atomic_json(Path(directory) / f'source-{result["tic"]}-{candidate["rank"]}-{sector}.json', review)
                checks.append({'sector': sector, **review['source_attribution'], 'pixel_sha256': review['sha256'],
                               'file': f'source-{result["tic"]}-{candidate["rank"]}-{sector}.json'})
            except (ArchiveError, ValueError) as exc:
                checks.append({'sector': sector, 'status': 'unresolved', 'reason': str(exc)})
        value = {'status': 'unresolved', 'sectors': checks, 'nearby_ephemerides': ephemerides,
                 'catalog_checks': pub_checks + toi_checks, 'gaia_status': gaia['status'],
                 'interpretation': 'Automatic evidence acquisition completed; localization is not planet validation. External source calibration and unresolved companions require scientific review.'}
        localizations = {c.get('localization') for c in checks}
        value['localization'] = 'sector_disagreement' if {'possible_nearby_source', 'consistent_with_target'}.issubset(localizations) else 'possible_nearby_source' if 'possible_nearby_source' in localizations else 'consistent_with_target' if localizations == {'consistent_with_target'} else 'unresolved'
        candidate['source_attribution'] = value
        candidate['pixel_status'] = value['localization']
        if retained is not None:
            candidate['physical_fit'] = fit_physical_transit(physical_data, candidate, star, result['candidates'])
            candidate['physical_fit']['analysis_lane'] = candidate.get('analysis_lane', 'legacy')
            candidate['validation'] = source_aware_validation(directory, result, candidate, physical_data)
        result['source_checks']['signals'].append({'rank': candidate['rank'], **value})
    atomic_json(Path(directory) / 'source-checks.json', result['source_checks'])
    return result['source_checks']
