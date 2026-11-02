"""Compose saved photometry and LEO's published pixel-vetting implementation."""
from __future__ import annotations

import hashlib
import gzip
from importlib.metadata import version
import io
import json
import logging
import math
import os
from pathlib import Path
import shutil
import tempfile
import time
from contextlib import contextmanager
from unittest.mock import patch
import zipfile

from .archive import ArchiveError, atomic_json, request_bytes, root
from .catalog_policy import consensus

PIXEL_REVISION = '2b13199132ce67f437b8cd9bb4eb128bd78e0d81'
INVESTIGATION_VERSION = 11  # 11: centroids rule out nearby stars; failed transit checks skip image checks
SOURCE_VERSION = 'flux-supported-source-3-source-offsets'
FIT_QUALITY_MIN = .3  # LEO-Vetter: below this the PRF fit should not be trusted
SYSTEMATIC_PIXELS = .2  # LEO-Vetter's stated accuracy of this fit at high SNR
CUTOUT_BYTES = 384 * 1024**2  # 55-day 200-second sectors (97, 98) are 195 MiB
SKIPPED = 'Skipped after a failed transit check.'


def raven_applicability(candidate, products):
    """No extrapolation of the released RAVEN models to unsupported inputs."""
    if candidate.get('period_days') is None or not .5 <= candidate['period_days'] <= 16:
        return {'status': 'unsupported', 'reason': 'Period outside RAVEN’s supported range.'}
    if candidate.get('depth_ppm') is None or candidate['depth_ppm'] <= 300:
        return {'status': 'unsupported', 'reason': 'Depth outside RAVEN’s supported range.'}
    if not any(p['pipeline'] == 'TESS-SPOC' and p['sector'] <= 55 for p in products):
        return {'status': 'unsupported', 'reason': 'Requires TESS-SPOC full-frame data from sectors 1–55.'}
    return {'status': 'not_evaluated', 'reason': 'RAVEN validation has not been run.'}


def sentence(text):
    """Upper-case only the first letter, keeping acronyms such as SNR."""
    return text[:1].upper() + text[1:]


def summarize(result, candidate, pixels, validation, archive=None):
    from .hunt import binary_text, catalogued_binary
    binary = catalogued_binary(result.get('tic'), candidate.get('period_days'))
    kind, match = consensus(candidate, binary)
    name = match['name'] if match else 'in a catalog'
    checks = result.get('known', {}).get('checks', [])
    catalog_complete = bool(checks) and all(c.get('status') == 'checked' for c in checks)
    missing = [c for c in checks if c.get('status') != 'checked']
    missing_catalogs = list(dict.fromkeys(c['source'] for c in missing))
    maintenance = next((c['error'] for c in missing if 'under maintenance' in c.get('error', '')), None)
    catalog_issue = (maintenance if maintenance else
                     f'{", ".join(missing_catalogs)} catalog unavailable.' if missing_catalogs else 'Catalog checks incomplete.')
    vet = candidate.get('vetting', {})
    joint = next((j for j in result.get('followup', {}).get('joint', {}).get('signals', []) if j['rank'] == candidate['rank']), None)
    rows = [
        {'key': 'catalog', 'label': 'Prior reports', 'status': 'clear' if catalog_complete else 'unavailable',
         'finding': f'Known planet {name}' if kind == 'confirmed' else f'Reported false positive {name}' if kind == 'rejected' else
                    f'Catalogued eclipsing binary ({binary_text(binary)})' if kind == 'binary' else
                    f'{", ".join(missing_catalogs)} unchecked' if missing_catalogs else
                    'Catalog checks incomplete' if not catalog_complete else
                    ('No match at these transit times' if not match else f'Earlier TESS pipeline signal {match["name"]}'
                     if match['source'] == 'TCE' else f'Known candidate {match["name"]}') if kind == 'unresolved' else 'No catalog match'},
        {'key': 'flux', 'label': 'Transit checks', 'status': vet.get('status', 'not_evaluated'),
         'finding': 'Passed' if vet.get('status') == 'clear' else
                    sentence('; '.join(c['description'] for c in vet.get('checks', []) if c.get('status') == 'concern')) or 'Concern found'
                    if vet.get('status') == 'concern' else 'Stellar properties missing' if vet.get('missing_stellar') else 'More evidence needed'},
        {'key': 'pixels', 'label': 'Signal location', 'status': pixels['status'], 'finding': pixels['finding']},
        {'key': 'timing', 'label': 'Other observations', 'status': 'clear' if joint and joint['status'] == 'refined' else 'not_evaluated',
         'finding': 'Period refined' if joint and joint['status'] == 'refined' else 'Period remains ambiguous' if joint and joint['status'] == 'ambiguous' else 'More observations needed'},
    ]
    archive_rows = (archive or {}).get('rows', [])
    rows[3:3] = archive_rows
    binary_context = bool(set(result.get('candidate_source', {}).get('provenance', {}).get('tags', []))
                          & {'binary-host', 'hot-secondary', 'secondary', 'odd-even', 'v-shaped'})
    if binary_context:
        rows.append({'key': 'binary_model', 'label': 'Binary host', 'status': 'not_evaluated',
                     'finding': 'Binary evidence needs a separate companion assessment; single-star validation assumptions are unqualified.'})
    archive_concern = next((row for row in archive_rows if row['status'] in {'concern', 'known'}), None)
    archive_gap = next((row for row in archive_rows if row['key'] in {'nearby', 'variables'}
                        and row['status'] not in {'clear', 'known', 'concern'}), None)
    concerns = [c['description'] for c in vet.get('checks', []) if c.get('status') == 'concern']
    issue = (f'Previously reported as a false positive: {name}.' if kind == 'rejected' else
             concerns[0] if concerns else catalog_issue if not catalog_complete else
             pixels['finding'] if pixels['status'] != 'clear' else
             archive_concern['finding'] if archive_concern else
             archive_gap['finding'] if archive_gap else
             'Transit checks need more evidence.' if vet.get('status') != 'clear' else
             'Period remains ambiguous.' if joint and joint['status'] == 'ambiguous' else
             'Literature review and planet validation remain.')
    # Ready means the available automatic source/flux checks support human review;
    # it never means "validated planet" or "new discovery".
    ready = (catalog_complete and kind in {'unmatched', 'unresolved'} and vet.get('status') == 'clear'
             and pixels['status'] == 'clear' and not archive_concern and not archive_gap and not binary_context and not (joint and joint['status'] == 'ambiguous')
             and result.get('catalog_timing', {}).get('status', 'clear') == 'clear'
             and not result.get('candidate_input_issue')
             and not result.get('input_errors')
             and not result.get('investigation_flux_repair', {}).get('retryable', False))
    if result.get('candidate_source'):
        rows = [row for row in rows if row['key'] != 'timing']
        coverage = f'{len(result["products"])} of {len(result.get("available_sectors", []))} available sectors measured.'
        if result.get('input_errors'):
            coverage += ' Could not load sectors ' + ', '.join(str(row['sector']) for row in result['input_errors']) + '; retry the checks.'
        rows.insert(0, {'key': 'inputs', 'label': 'TESS observations',
                        'status': 'unavailable' if result.get('candidate_input_issue') or result.get('input_errors') else 'clear',
                        'finding': result.get('candidate_input_issue') or coverage})
        if result.get('catalog_timing'):
            label = 'SPOC ephemeris' if result['candidate_source'].get('source') == 'TCE' else 'Published ephemeris'
            rows.insert(1, {'key': 'ephemeris', 'label': label, **{k: result['catalog_timing'][k] for k in ('status', 'finding')}})
            if result['catalog_timing']['status'] != 'clear':
                issue = result['catalog_timing']['finding']
        if result.get('candidate_input_issue'):
            issue = result['candidate_input_issue']
        elif result.get('input_errors'):
            issue = coverage
    if kind in {'confirmed', 'rejected', 'binary'}:
        issue = (f'Already a confirmed planet: {name}.' if kind == 'confirmed' else f'Previously reported as a false positive: {name}.'
                 if kind == 'rejected' else f'Already catalogued as an eclipsing binary ({binary_text(binary)}).')
    transient_catalog = (bool(missing) and all(c.get('failure_kind') == 'service' for c in missing)
                         and pixels['status'] != 'unavailable'
                         and not result.get('investigation_flux_repair', {}).get('retryable', False))
    unavailable = next((row['finding'] for row in rows if row['status'] == 'unavailable'), None)
    summary = {'state': 'reported' if kind in {'confirmed', 'rejected', 'binary'} else 'ready' if ready else 'needs_followup', 'issue': issue, 'checks': rows,
            'retry_reason': unavailable or (catalog_issue if not catalog_complete else None),
            'catalog_class': kind, 'novelty_verified': False, 'planet_validated': False,
            'retry_kind': 'catalog' if transient_catalog else 'checks',
            'retry_at': max((c.get('retry_at') or 0 for c in missing), default=0),
            'retryable': kind not in {'confirmed', 'rejected', 'binary'} and (result.get('input_retryable', False) if result.get('candidate_input_issue') else result.get('input_retryable', False) or pixels['status'] == 'unavailable' or not catalog_complete
                                                                  or any(row['status'] == 'unavailable' for row in archive_rows)
                                                                  or result.get('investigation_flux_repair', {}).get('retryable', False))}
    from .decision import assess
    summary.update(assess(result, candidate, pixels, archive, summary))
    return summary


def repair_flux(directory, result, progress, rank=None):
    """Refresh missing stellar inputs and vet saved cadences, never redo BLS."""
    from .archive import star_details
    from .reports import build_reports, stellar_inputs, VETTING_VERSION, COVARIANCE_PHOTOMETRY_VERSION
    selected = [c for c in result['candidates'] if rank is None or c['rank'] == rank]
    unmeasured_covariance = any(c.get('covariance_review', {}).get('origin') == 'covariance'
                               and c.get('vetting', {}).get('photometry_policy', {}).get('version') != COVARIANCE_PHOTOMETRY_VERSION
                               for c in selected)
    incomplete = unmeasured_covariance or any(c.get('vetting', {}).get('status') == 'not_evaluated' for c in selected)
    if not incomplete:
        if result.get('investigation_flux_repair'):
            result['investigation_flux_repair']['retryable'] = False
        return
    before = result.get('star', {})
    repair = {'checked_at': time.time(), 'recomputed': False, 'retryable': False}
    try:
        if unmeasured_covariance and stellar_inputs(before) is not None:
            repair['stellar_lookup'] = 'retained_complete_inputs'
        else:
            current = star_details([result['tic']]).get(result['tic'], {})
            result['star'] = {**before, **{k: v for k, v in current.items() if v is not None}}
            repair['stellar_lookup'] = 'checked' if current else 'unavailable'
            repair['retryable'] = not bool(current)
    except ArchiveError as exc:
        repair.update(stellar_lookup='unavailable', retryable=True, error=str(exc))
    numerical_failure = any(c.get('vetting', {}).get('reason', '').startswith('LEO-Vetter could not evaluate') for c in selected)
    fields = ('teff', 'logg', 'radius', 'mass', 'metallicity', 'teff_error', 'radius_error', 'mass_error')
    stellar_changed = any(before.get(k) != result.get('star', {}).get(k) for k in fields)
    if result.get('vetting_version', 0) < VETTING_VERSION or stellar_changed or numerical_failure or unmeasured_covariance:
        progress(25, 'Completing transit checks', 'vetting')
        # Preserve the old provenance and break image hard links before a
        # renderer overwrites them. Original discovery evidence is immutable.
        reference = directory / 'source-reference.json'
        original = directory / 'search-source-reference.json'
        if reference.exists() and not original.exists():
            shutil.copyfile(reference, original)
        for figure in directory.glob('figure-*.png'):
            if figure.stat().st_nlink > 1:
                content = figure.read_bytes()
                figure.unlink()
                figure.write_bytes(content)
        try:
            if all(c.get('covariance_review', {}).get('origin') == 'covariance' for c in selected):
                from .reports import vet_covariance_hypothesis
                for candidate in selected:
                    vet_covariance_hypothesis(directory, result, candidate)
            else:
                build_reports(directory, result)
            repair['recomputed'] = True
            if any(c.get('vetting', {}).get('reason', '').startswith('LEO-Vetter could not evaluate')
                   for c in selected):
                repair.update(retryable=True, error='Transit checks could not finish.')
        except Exception:
            logging.exception('Investigation transit checks failed for %s', result['tic'])
            repair.update(retryable=True, error='Transit checks could not finish.')
    result['investigation_flux_repair'] = repair


def draw_transit(directory, result, candidate, progress):
    """Draw this signal's folded transit from the saved measurements when the search deferred its figures.

    Survey searches skip figures until someone opens the signal, so automatic
    investigations would otherwise report without a transit plot. No measurement
    is recomputed; only this signal is drawn.
    """
    if result.get('candidate_input_issue') or any('-fold-' in f.get('file', '') for f in candidate.get('figures') or []):
        return
    progress(28, 'Drawing the transit', 'vetting')
    # Figures linked from the original search must not be overwritten through the link.
    for figure in directory.glob('figure-*.png'):
        if figure.stat().st_nlink > 1:
            content = figure.read_bytes()
            figure.unlink()
            figure.write_bytes(content)
    try:
        from .reports import build_reports
        build_reports(directory, result, vet=False, ranks={candidate['rank']})
    except Exception:
        logging.exception('Investigation transit figure failed for %s', result['tic'])


def source_plan(result, candidate):
    """Locate a deficit where this timing hypothesis was actually measured."""
    ordered = list(dict.fromkeys([int(p['sector']) for p in result.get('products', [])]
                                + [int(row['sector']) for row in result.get('followup', {}).get('sectors', [])]))
    available = set(ordered)
    measurements = []
    for row in candidate.get('vetting', {}).get('sector_measurements', candidate.get('sectors', [])):
        measurements.append((row['sector'], row.get('depth_ppm'), row.get('error_ppm')))
    for row in result.get('followup', {}).get('sectors', []):
        for signal in row.get('signals', []):
            depth = signal.get('stats', {}).get('depth')
            if signal.get('rank') == candidate['rank'] and isinstance(depth, (list, tuple)) and len(depth) == 2:
                measurements.append((row['sector'], *depth))
    scores = {}
    for sector, depth, error in measurements:
        if (isinstance(depth, (int, float)) and isinstance(error, (int, float))
                and math.isfinite(depth) and math.isfinite(error) and error > 0):
            scores[int(sector)] = depth / error
    if measurements:
        sectors = sorted((s for s in available if scores.get(s, 0) >= 3), key=lambda s: (-scores[s], s))
    else:
        # Legacy results may not retain per-sector depths. A known reference
        # scope still takes precedence over unrelated downloaded observations.
        references = candidate.get('covariance_review', {}).get('source_sectors')
        sectors = [s for s in ordered if s in references] if references else ordered
    return {'sectors': sectors, 'measured_depth_snr': {str(s): v for s, v in scores.items()},
            'policy': 'Use sectors with positive measured depth SNR >= 3 at the selected timing; strongest first. Legacy records without depth measurements retain their declared reference scope. This is image applicability, not planet validation.'}


def source_identity(result, candidate):
    plan = source_plan(result, candidate)
    payload = {'version': SOURCE_VERSION, 'tic': result['tic'],
               'ephemeris': {k: candidate.get(k) for k in ('period_days', 'epoch_btjd', 'duration_hours')},
               'position': {k: result.get('star', {}).get(k) for k in ('ra', 'dec')}, 'plan': plan,
               'products': [{k: p.get(k) for k in ('sector', 'uri', 'sha256')}
                            for p in [*result.get('products', []),
                                      *(row.get('product', {'sector': row['sector']})
                                        for row in result.get('followup', {}).get('sectors', []))]
                            if p.get('sector') in plan['sectors']]}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()


@contextmanager
def legacy_cutout(path):
    """A TESScut file transit-diffImage can read; the retained download is not changed.

    transit-diffImage reads the cutout WCS from TESScut's former per-column keywords
    (1CRPX4, 1CRVL4, 1CRV4P). astrocut 1.x keeps that WCS only on the APERTURE
    extension and drops the cutout's CCD corner, so every source check failed with
    "Keyword '1CRPX4' not found". A temporary copy restores them. The corner is
    tess-point's CCD position of the WCS reference, rounded: on all 218 retained
    astrocut 0.11 cutouts this recovered the recorded corner (largest error 0.39 px).
    """
    from astropy.io import fits
    import tess_stars2px
    with fits.open(path, memmap=False) as hdus:
        table = hdus[1].header
        if '1CRV4P' in table or 'APERTURE' not in hdus:
            yield path
            return
        wcs, primary = hdus['APERTURE'].header, hdus[0].header
        sector, camera, ccd = primary['SECTOR'], primary['CAMERA'], primary['CCD']
        _, _, _, sectors, cameras, ccds, cols, rows, _ = tess_stars2px.tess_stars2px_function_entry(
            0, wcs['CRVAL1'], wcs['CRVAL2'], aberrate=True, trySector=sector)
        on = (sectors == sector) & (cameras == camera) & (ccds == ccd)
        if not on.any():
            yield path
            return
        table['1CRPX4'], table['2CRPX4'] = wcs['CRPIX1'], wcs['CRPIX2']
        table['1CRVL4'], table['2CRVL4'] = wcs['CRVAL1'], wcs['CRVAL2']
        table['1CRV4P'] = int(round(cols[on][0] - wcs['CRPIX1'] + 1))
        table['2CRV4P'] = int(round(rows[on][0] - wcs['CRPIX2'] + 1))
        folder = tempfile.mkdtemp(prefix='cutout-')
        copy = Path(folder) / Path(path).name
        # Streamed: a 55-day sector would otherwise hold three in-memory copies.
        with gzip.open(copy, 'wb', compresslevel=1) as stream:
            hdus.writeto(stream)
    try:
        yield str(copy)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def source_offset(prf, fit, centroid, images, catalogue, epoch_btjd):
    """Where the difference image puts the transit source, relative to the target, and its 1σ radius.

    The difference image's pixel errors are propagated through transit-diffImage's
    unweighted PRF fit (sandwich covariance), then a 0.2-pixel systematic term,
    LEO-Vetter's stated accuracy at high SNR, is added in quadrature. This is more
    conservative than SPOC, whose offsets under 7.5″ are not significant at 3σ.
    """
    import numpy as np
    from transitDiffImage import transitCentroids
    from transitDiffImage.tessDiffImage import pix_to_ra_dec
    image = np.asarray(images['diffImage'], dtype=float)
    sigma = np.asarray(images['diffImageSigma'], dtype=float)
    fit = np.asarray(fit, dtype=float)
    if not (np.isfinite(image).all() and np.isfinite(sigma).all() and np.isfinite(fit).all()):
        return None
    columns = []
    for axis in (0, 1):
        step = np.zeros(4)
        step[axis] = 1e-3
        columns.append((transitCentroids.render_prf(prf, fit + step, catalogue)
                        - transitCentroids.render_prf(prf, fit - step, catalogue)).ravel() / 2e-3)
    columns.append(np.asarray(prf.evaluate(fit[0] - catalogue['dCol'] + .5, fit[1] - catalogue['dRow'] + .5), dtype=float).ravel())
    columns.append(np.ones(image.size))
    jacobian = np.column_stack(columns)
    try:
        bread = np.linalg.inv(jacobian.T @ jacobian)
    except np.linalg.LinAlgError:
        return None
    covariance = (bread @ (jacobian.T * sigma.ravel() ** 2) @ jacobian @ bread)[:2, :2]
    sector, camera, ccd = (int(centroid[k]) for k in ('sector', 'cam', 'ccd'))
    ra0, dec0 = float(catalogue['correctedRa'][0]), float(catalogue['correctedDec'][0])

    def sky(column, row):
        ra, dec = pix_to_ra_dec(sector, camera, ccd, column, row)
        return np.array([((ra - ra0 + 180) % 360 - 180) * math.cos(math.radians(dec0)) * 3600, (dec - dec0) * 3600])
    position = sky(fit[0], fit[1])
    scale = np.column_stack([(sky(fit[0] + .5, fit[1]) - sky(fit[0] - .5, fit[1])),
                             (sky(fit[0], fit[1] + .5) - sky(fit[0], fit[1] - .5))])
    propagated = math.sqrt(max(0., float(np.linalg.eigvalsh(scale @ covariance @ scale.T).max())))
    total = math.hypot(propagated, SYSTEMATIC_PIXELS * math.sqrt(abs(np.linalg.det(scale))))
    if not math.isfinite(total):
        return None
    return {'sector': sector, 'quality': float(centroid['quality']), 'east_arcsec': float(position[0]), 'north_arcsec': float(position[1]),
            'propagated_arcsec': propagated, 'sigma_arcsec': total, 'epoch_btjd': epoch_btjd}


def source_check(directory, result, candidate, progress):
    plan = source_plan(result, candidate)
    identity = {'method_version': SOURCE_VERSION, 'input_sha256': source_identity(result, candidate), 'selection': plan}
    if not plan['sectors']:
        return {**identity, 'status': 'not_evaluated',
                'finding': 'No sector has a sufficiently measured transit for source localisation; more photometry is needed.'}
    import numpy as np
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from astropy.io import fits
    from astroquery.mast import Catalogs
    from leo_vetter import pixel, thresholds
    from .tess_prf import CompleteGridTessPRF, GRID_VERSION
    from .reports import json_numbers

    star = result.get('star', {})
    if any(star.get(k) is None or not math.isfinite(star[k]) for k in ('ra', 'dec')):
        return {**identity, 'status': 'unavailable', 'finding': 'Stellar coordinates unavailable.'}
    # LEO stops after two measured sectors; later ones stand in for any that fail.
    sectors = plan['sectors']
    star_data = pixel.star_dict(int(result['tic']), star['ra'], star['dec'])
    star_data['planetData'] = [pixel.planet_dict(int(result['tic']), candidate['rank'], candidate['period_days'], candidate['epoch_btjd'], candidate['duration_hours'] / 24)]
    retained = directory / 'pixel-evidence'
    retained.mkdir(exist_ok=True)
    manifest = retained / 'downloads.json'
    downloads = json.loads(manifest.read_text()) if manifest.exists() else []
    written = []

    def bounded_cutout(tdi, fitsNum=0):
        (Path(tdi.outputDir) / tdi.ticName).mkdir(parents=True, exist_ok=True)
        params = {'ra': star['ra'], 'dec': star['dec'], 'sector': int(tdi.ticData['sector']), 'x': 21, 'y': 21, 'units': 'px'}
        progress(35, f'Downloading sector {params["sector"]} images', 'pixels')
        content = request_bytes('https://mast.stsci.edu/tesscut/api/v0.1/astrocut', params=params, max_bytes=CUTOUT_BYTES, timeout=180)
        # Only the difference images and their catalogue are kept; the cutout is
        # removed once measured and can be fetched again with this query and hash.
        filename = retained / f'sector-{params["sector"]}.fits.gz'
        digest = hashlib.sha256()
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            members = [m for m in archive.infolist() if m.filename.lower().endswith('.fits')]
            if len(members) != 1 or members[0].file_size > CUTOUT_BYTES:
                raise ArchiveError('Pixel cutout exceeds the investigation budget.')
            written.append(filename)
            with archive.open(members[0]) as source, gzip.open(filename, 'wb', compresslevel=1) as target:
                for chunk in iter(lambda: source.read(1 << 22), b''):
                    digest.update(chunk)
                    target.write(chunk)
        del content
        with fits.open(filename) as hdus:
            if hdus[0].header.get('SECTOR') != params['sector'] or (hdus[1].columns['FLUX'].dim or '').replace(' ', '') != '(21,21)':
                raise ArchiveError('Pixel cutout identity could not be verified.')
            if hdus[1].header.get('TIMESYS', hdus[0].header.get('TIMESYS')) != 'TDB':
                raise ArchiveError('Pixel cutout uses an unsupported time system.')
        downloads.append({'fits_sha256': digest.hexdigest(), 'bytes': members[0].file_size, 'retained': False, 'query': params,
                          'url': 'https://mast.stsci.edu/tesscut/api/v0.1/astrocut'})
        atomic_json(manifest, downloads)
        return [str(filename)]

    fits_open = fits.open
    pickle_dump = pixel.tessDiffImage.pickle.dump
    def compact_intermediate(payload, stream, *args, **kwargs):
        # LEO only reads the images and catalogue. Avoid a second, uncompressed
        # copy of every cadence in the package's temporary pickle; the original
        # lossless FITS remains in the export. No pixel or centroid math changes.
        name = Path(getattr(stream, 'name', ''))
        if name.parent.parent == retained and name.name.startswith('imageData_') and isinstance(payload, list) and len(payload) == 7:
            payload = payload[:2]
        return pickle_dump(payload, stream, *args, **kwargs)
    cadence_data = pixel.tessDiffImage.tessDiffImage.get_cadence_data
    make_image = pixel.tessDiffImage.tessDiffImage.make_ffi_difference_image
    failures = []
    def checked_image(tdi, *args, **kwargs):
        try:
            return make_image(tdi, *args, **kwargs)
        except (KeyError, ValueError, FileNotFoundError) as exc:
            # LEO catches these and continues to the next sector. Keep the
            # distinction between missing inputs and an inconclusive image so
            # an archive outage can retry automatically.
            failures.append({'sector': int(tdi.ticData['sector']), 'reason': str(exc)})
            raise
    epochs = {}
    def checked_cadences(tdi, filename):
        with legacy_cutout(filename) as readable:
            payload = cadence_data(tdi, readable)
        # The bundled TESS ephemeris does not cover every new sector. Its missing
        # corrections must never silently enter a source-location assessment.
        valid = np.asarray(payload['validBarycentricCorrection'], dtype=bool)
        finite_times = np.isfinite(payload['rawTime'])
        if not valid[finite_times].all():
            from .tess_timing import load_current_kernels
            progress(45, 'Checking image timing', 'pixels')
            load_current_kernels(retained, payload['rawTime'] - payload['ffiBarycentricCorrection'] + 2457000, downloads)
            with legacy_cutout(filename) as readable:
                payload = cadence_data(tdi, readable)
            valid = np.asarray(payload['validBarycentricCorrection'], dtype=bool)
            if not valid[finite_times].all():
                raise ArchiveError('TESS timing correction is unavailable for this sector.')
        # transit-diffImage moves catalogue stars to this mean time.
        epochs[int(tdi.ticData['sector'])] = float(np.nanmean(payload['time']))
        return payload
    centroid_fit = pixel.transitCentroids.tess_PRF_centroid
    fits_used = []
    def recorded_fit(prf, *args, **kwargs):
        fitted = centroid_fit(prf, *args, **kwargs)
        fits_used.append((prf, fitted[0]))
        return fitted
    def secure_fits(path, *args, **kwargs):
        if isinstance(path, str) and path.startswith('http://archive.stsci.edu/'):
            path = path.replace('http://', 'https://', 1)
        if isinstance(path, str) and path.startswith('https://archive.stsci.edu/'):
            data = request_bytes(path, max_bytes=16 * 1024**2, timeout=45)
            name = 'prf-' + hashlib.sha256(path.encode()).hexdigest()[:16] + '.fits'
            dest = retained / name
            dest.write_bytes(data)
            downloads.append({'file': str(dest.relative_to(directory)), 'url': path, 'sha256': hashlib.sha256(data).hexdigest()})
            atomic_json(manifest, downloads)
            path = io.BytesIO(data)
        return fits_open(path, *args, **kwargs)

    progress(35, 'Locating the transit source', 'pixels')
    with patch.object(pixel.tessprfmodel, 'SimpleTessPRF', CompleteGridTessPRF), patch.object(Catalogs._portal_api_connection, 'TIMEOUT', 45), patch.object(pixel.tessDiffImage.tessDiffImage, 'get_tess_cut', bounded_cutout), patch.object(pixel.tessDiffImage.tessDiffImage, 'get_cadence_data', checked_cadences), patch.object(pixel.tessDiffImage.tessDiffImage, 'make_ffi_difference_image', checked_image), patch.object(pixel.tessDiffImage.pickle, 'dump', compact_intermediate), patch.object(fits, 'open', secure_fits), patch.object(pixel.transitCentroids, 'tess_PRF_centroid', recorded_fit):
        try:
            tdi, good_sectors, data, centroids = pixel.multisector_images(star_data, sectors, save_dir=str(retained), max_sectors=2, nPixOnSide=21, cleanFiles=False)
        finally:
            for filename in written:
                filename.unlink(missing_ok=True)
    atomic_json(retained / 'downloads.json', downloads)
    versions = {name: version(name) for name in ('leo-vetter', 'transit-diffimage', 'tess-point', 'spiceypy', 'astropy', 'numpy')}
    common = {**identity, 'software': versions, 'source_revision': PIXEL_REVISION, 'prf_grid_version': GRID_VERSION, 'sectors_requested': sectors, 'sectors_measured': good_sectors,
              'centroids': json_numbers(centroids), 'downloads': downloads, 'input_failures': failures,
              'method': 'LEO-Vetter multisector_images / transit-diffImage PRF centroid with complete 25-tile calibration grid; unchanged LEO offset threshold',
              'limitations': ['At most two sectors and 21 × 21 pixel cutouts.', 'A passing centroid test does not rule out unresolved blends.', 'No survey-specific completeness calibration.',
                              'Cutouts are not kept; each query and SHA-256 is recorded.']}
    if not centroids:
        # An oversized cutout fails identically on every retry.
        oversized = bool(failures) and all('budget' in failure['reason'] for failure in failures)
        return {**common, 'status': 'unavailable' if failures and not oversized else 'not_evaluated',
                'finding': 'Image cutouts too large to check.' if oversized else
                           'Source checks unavailable.' if failures else 'Transit source could not be located.'}
    # Store package-produced arrays/catalogues as JSON/NPZ, never deserialize any
    # externally supplied pickle. Upstream's local intermediate pickles are removed.
    for sector, payload in zip(good_sectors, data):
        atomic_json(retained / f'images-{sector}.json', json_numbers({'images': payload[0], 'catalogue': payload[1]}))
    valid = [c for c in centroids if np.isfinite(c['quality']) and c['quality'] > 0 and np.isfinite(c['offset_arc'])]
    if not valid:
        return {**common, 'status': 'not_evaluated', 'finding': 'Transit source could not be located.'}
    best = max(valid, key=lambda c: c['quality'])
    metrics = {'offset_qual': best['offset_arc']}
    failed, _ = thresholds.offset(metrics, thresholds._default_thresholds)
    offsets = []
    for (prf, fitted), sector, payload, centroid in zip(fits_used, good_sectors, data, centroids):
        if not np.isfinite(centroid['quality']) or centroid['quality'] < FIT_QUALITY_MIN:
            continue
        try:
            offset = source_offset(prf, fitted, centroid, payload[0], payload[1], epochs.get(sector))
        except Exception:
            logging.exception('Source position uncertainty failed for sector %s', sector)
            offset = None
        if offset:
            offsets.append(offset)
    figure = draw_source(directory, result['tic'], candidate['rank'], tdi, good_sectors, data)
    plt.close('all')
    return {**common, 'status': 'concern' if failed else 'clear',
            'finding': 'Signal may come from a nearby star.' if failed else 'Centroid test passed',
            'metrics': json_numbers(metrics), 'threshold_arcsec': thresholds._default_thresholds['offset'],
            'source_offsets': json_numbers(offsets),
            'source_exclusion': f'A nearby star is ruled out when every sector with fit quality ≥ {FIT_QUALITY_MIN} places the source over 3σ from it; '
                                f'σ adds {SYSTEMATIC_PIXELS} pixel in quadrature to the propagated pixel errors.',
            'figure': figure}


def draw_source(directory, tic, rank, tdi, sectors, data):
    import matplotlib.pyplot as plt
    from leo_vetter import plots
    figure = directory / f'figure-{tic}-source-{rank}.png'
    plots.plot_diffimages(int(tic), rank, tdi, sectors, data)
    fig = plt.gcf()
    if len(sectors) == 1:
        # LEO allocates an unused second row even for one sector. Remove only
        # those empty axes; preserve every scientific panel and its annotations.
        for ax in fig.axes[4:8]:
            ax.remove()
    fig.savefig(figure, bbox_inches='tight', dpi=150)
    plt.close(fig)
    return {'file': figure.name, 'label': 'Signal location', 'package': 'LEO-Vetter plot_diffimages', 'sha256': hashlib.sha256(figure.read_bytes()).hexdigest()}


def replot_source(directory):
    """Regenerate the package figure from saved arrays/catalogues, fully offline."""
    import numpy as np
    import matplotlib
    matplotlib.use('Agg')
    from transitDiffImage.tessDiffImage import tessDiffImage
    report = json.loads((directory / 'investigation.json').read_text())
    sectors = report['pixels'].get('sectors_measured', [])
    if not sectors:
        return
    tdi = object.__new__(tessDiffImage)
    tdi.dMagThreshold = 4
    data = []
    for sector in sectors:
        payload = json.loads((directory / 'pixel-evidence' / f'images-{sector}.json').read_text())
        data.append([{k: np.asarray(v) if isinstance(v, list) else v for k, v in payload[key].items()} for key in ('images', 'catalogue')])
    return draw_source(directory, report['tic'], report['rank'], tdi, sectors, data)


def pixel_checks(directory, previous, result, candidate, progress):
    """Signal location from TESS images; an unchanged earlier measurement is reused."""
    tic = result['tic']
    pixel_path = directory / 'source-check.json'
    expected_source = source_identity(result, candidate)
    if previous and not pixel_path.exists():
        previous_check = previous / 'source-check.json'
        saved_check = json.loads(previous_check.read_text()) if previous_check.exists() else {}
        if (saved_check.get('status') in {'clear', 'concern'} and saved_check.get('method_version') == SOURCE_VERSION
                and saved_check.get('input_sha256') == expected_source):
            for pattern in ('source-check.json', 'pixel-evidence/**/*', f'figure-{tic}-source-{candidate["rank"]}.png'):
                for item in previous.glob(pattern):
                    if item.is_file():
                        dest = directory / item.relative_to(previous)
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        if not dest.exists():
                            os.link(item, dest)
    saved_check = json.loads(pixel_path.read_text()) if pixel_path.exists() else {}
    if saved_check.get('method_version') == SOURCE_VERSION and saved_check.get('input_sha256') == expected_source:
        pixels = saved_check
    elif result.get('candidate_input_issue'):
        pixels = {'status': 'not_evaluated', 'finding': 'Transit measurements are needed before checking the signal location.'}
        atomic_json(pixel_path, pixels)
    else:
        if saved_check:
            atomic_json(directory / ('source-check-previous-' + hashlib.sha256(pixel_path.read_bytes()).hexdigest()[:12] + '.json'), saved_check)
        try:
            pixels = source_check(directory, result, candidate, progress)
        except Exception:
            logging.exception('Investigation source checks failed')
            pixels = {'status': 'unavailable', 'finding': 'Source checks unavailable.'}
        atomic_json(pixel_path, pixels)
    # Local intermediate pickles are not necessary for the export or subsequent checks.
    for item in (directory / 'pixel-evidence').rglob('*.pickle'):
        item.unlink()
    return pixels


def run(directory, request, progress):
    publish = progress
    last_progress = 0
    def progress(percent, message, stage='investigating'):
        nonlocal last_progress
        last_progress = max(last_progress, percent)
        publish(last_progress, message, stage)

    from .manager import DiscoveryManager
    manager = DiscoveryManager()
    catalog_seed = request.get('catalog_candidate') if request.get('source_type') == 'catalog' else None
    source = directory if catalog_seed else manager.directory(request['owner'], request['source_job'])
    tic = request['targets'][0]
    report_path = directory / 'investigation.json'
    if report_path.exists():
        from .dossier import ensure as ensure_dossier
        ensure_dossier(directory)
        atomic_json(directory / 'outcome.json', {'state': 'complete', 'message': 'Investigation complete'})
        return
    if catalog_seed:
        from .catalog_candidates import canonical_bytes
        source_bytes = canonical_bytes(catalog_seed)
    else:
        source_bytes = (source / f'result-{tic}.json').read_bytes()
    if hashlib.sha256(source_bytes).hexdigest() != request['source_hash']:
        raise ValueError('Investigation evidence changed before processing.')
    result = None if catalog_seed else json.loads(source_bytes)
    previous = None
    if request.get('reuse_job') and not (catalog_seed and request.get('refresh_inputs')):
        previous_job = manager.read(request['owner'], request['reuse_job'])
        if previous_job.get('source_hash') == request['source_hash'] and previous_job.get('rank') == request['rank']:
            previous = manager.directory(request['owner'], request['reuse_job'])
            previous_result = previous / f'result-{tic}.json'
            if previous_result.exists():
                saved = json.loads(previous_result.read_text())
                if not catalog_seed or not (saved.get('candidate_input_issue') or saved.get('input_errors')):
                    result = saved
                    source = previous
    if result is None:
        checkpoint = directory / f'result-{tic}.json'
        saved = json.loads(checkpoint.read_text()) if checkpoint.exists() else None
        if (saved and not request.get('refresh_inputs') and not saved.get('candidate_input_issue')
                and not saved.get('input_errors')):
            result = saved
            previous = None  # Current-job checkpoints already own their derived evidence.
        else:
            previous = None  # New/changed photometry must get fresh source checks too.
            from .catalog_candidates import prepare
            result = prepare(directory, request, progress)
    candidate = next(c for c in result['candidates'] if c['rank'] == request['rank'])
    # Rubin rights attach to an account. Public-photon survey evidence is shared
    # across accounts, so it cannot carry that account's restricted photometry.
    result['archive_access'] = {'rubin_allowed': not request.get('shared')
                               and request.get('owner') == os.environ.get('EXOPLANET_WORLD_RUBIN_OWNER')}
    # Catalog/image requests can time out after successful numerical work. Make
    # that work durable before beginning the next independent stage.
    atomic_json(directory / f'result-{tic}.json', result)
    progress(19 if catalog_seed else 10, 'Gathering saved evidence', 'gathering')
    for pattern in ('catalog-candidate.json', 'curve-*.csv', 'curve-*.npz', 'heldout-*.csv', 'heldout-*.npz', '*.meta.json',
                    'prediction-*.json', 'figure-*.png', 'pixels-*.json', 'pixels-*.fits',
                    'source-*.json', 'gaia-*.csv', 'validation-*',
                    '*-source-reference.json', 'source/**/*.py', 'followup-source/**/*.py',
                    'recheck-source/**/*.py', 'search-source/**/*.py', 'render-source/**/*.py',
                    'attribution-source/**/*.py'):
        for item in source.glob(pattern):
            if not item.is_file() or item.name == 'source-check.json':
                continue
            destination = directory / item.relative_to(source)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.exists():
                os.link(item, destination)
    # Preserve the exact pre-refresh result cited by source_sha256 in the report.
    (directory / 'original-result.json').write_bytes(canonical_bytes(result) if catalog_seed else source_bytes)
    snapshots = directory / 'investigation-source' / 'app' / 'discovery'
    snapshots.mkdir(parents=True, exist_ok=True)
    (snapshots.parent / '__init__.py').touch()
    from .evidence import share_source_file
    for item in Path(__file__).parent.glob('*.py'):
        share_source_file(item.read_bytes(), snapshots / item.name)
    progress(20, 'Checking prior reports', 'catalogs')
    from .archive import retry_failed_catalogs
    with retry_failed_catalogs(bool(request.get('refresh_catalogs'))):
        if not result.get('candidate_input_issue'):
            refresh_catalogs(result, directory)
            repair_flux(directory, result, progress, request['rank'])
    if catalog_seed:
        from .catalog_candidates import retain_identity
        retain_identity(result, candidate)
    draw_transit(directory, result, candidate, progress)
    atomic_json(directory / f'result-{tic}.json', result)
    if candidate.get('vetting', {}).get('status') == 'concern':
        # LEO-Vetter runs its pixel test only on signals passing every light-curve
        # test. A failed one cannot become ready, so images and archives wait.
        pixels = {'status': 'not_evaluated', 'finding': SKIPPED}
        archive = {'rows': [], 'skipped': SKIPPED}
    else:
        pixels = pixel_checks(directory, previous, result, candidate, progress)
        archive = archive_checks(directory, previous, result, candidate, progress, pixels)
    progress(85, 'Preparing the report', 'reporting')
    validation = raven_applicability(candidate, result['products'])
    validation.update(tool='RAVEN', source='https://github.com/ahadjigeorghiou/RAVEN-Pipeline')
    from .archive_checks import compact
    report = {**summarize(result, candidate, pixels, validation, archive), 'tic': tic, 'rank': candidate['rank'],
              'created_at': time.time(), 'source_job': request['source_job'], 'source_sha256': request['source_hash'],
              'source_type': 'catalog' if catalog_seed else 'discovery',
              'source_document': 'catalog-candidate.json' if catalog_seed else 'original-result.json',
              'pixels': pixels, 'archive': compact(archive), 'validation': validation, 'method_version': f'investigation-{INVESTIGATION_VERSION}'}
    # A machine-readable handoff for a separately reviewed RAVEN runtime. Never
    # fabricate probabilities when the released model is unavailable/inapplicable.
    atomic_json(directory / 'validation-input.json', {'ticid': tic, 'candidate': candidate['rank'],
        'period_days': candidate['period_days'], 'epoch_btjd': candidate['epoch_btjd'], 'duration_hours': candidate['duration_hours'],
        'depth_ppm': candidate.get('depth_ppm'), 'products': result['products'], 'applicability': validation})
    atomic_json(report_path, report)
    from .dossier import write as write_dossier
    write_dossier(directory, request, result, candidate, report, previous)
    lines = [f'TIC {tic} — signal {candidate["rank"]}', '', report['issue'], '']
    lines += [f'{c["label"]}: {c["finding"]}' for c in report['checks']]
    lines += ['', 'No new-discovery or planet-validation claim is made.',
              'Scientific methods, software versions, source data hashes and limitations: investigation.json and search.json.',
              'Source images: LEO-Vetter / transit-diffImage.',
              'Archive checks: archive-checks.json, archive-evidence/.',
              'https://github.com/mkunimoto/LEO-Vetter', 'https://github.com/stevepur/transit-diffImage',
              f'Literature: https://ui.adsabs.harvard.edu/search/q=TIC%20{tic}',
              f'ExoFOP: https://exofop.ipac.caltech.edu/tess/target.php?id={tic}']
    (directory / 'report.txt').write_text('\n'.join(lines) + '\n')
    atomic_json(directory / 'outcome.json', {'state': 'complete', 'message': 'Investigation complete'})


def archive_checks(directory, previous, result, candidate, progress, pixels=None):
    """Nearby-star, variable-star, ZTF/Rubin and LCO checks; completed parts of a retry are reused."""
    path = directory / 'archive-checks.json'
    if path.exists():
        return json.loads(path.read_text())
    if result.get('candidate_input_issue'):
        return {'rows': [], 'skipped': 'Transit measurements are needed before the archive checks.'}
    earlier = None
    if previous and (previous / 'archive-checks.json').exists():
        earlier = json.loads((previous / 'archive-checks.json').read_text())
        for item in (previous / 'archive-evidence').rglob('*'):
            if not result.get('archive_access', {}).get('rubin_allowed', True) and 'rubin' in item.relative_to(previous / 'archive-evidence').parts:
                continue
            destination = directory / item.relative_to(previous)
            if item.is_file() and not destination.exists():
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.link(item, destination)
    from .archive_checks import run as run_archive_checks
    try:
        archive = run_archive_checks(directory, result, candidate, progress, earlier, (pixels or {}).get('source_offsets', []))
    except Exception:
        logging.exception('Investigation archive checks failed')
        archive = {'rows': [{'key': 'nearby', 'label': 'Archive checks', 'status': 'unavailable', 'finding': 'Archive checks could not finish.'}]}
    atomic_json(path, archive)
    return archive


def refresh_catalogs(result, directory=None):
    from .archive import known_signals
    from .recheck import refresh_matches
    previous = result.get('known', {})
    current = known_signals(result['tic'], [p['sector'] for p in result['products']])
    unavailable = {c['source'] for c in current.get('checks', []) if c.get('status') != 'checked'}
    for item in previous.get('signals', []):
        source = 'TCE (selected sectors)' if item['source'] == 'TCE' else item['source']
        if source in unavailable and not any((r['source'], r['name']) == (item['source'], item['name']) for r in current['signals']):
            current['signals'].append({**item, 'retained_from_previous_check': True})
    result['known'] = current
    refresh_matches(result, directory)
