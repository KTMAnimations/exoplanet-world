"""Catalog-seeded investigations, separate from independently searched signals."""
from __future__ import annotations

import hashlib
import json
import math
import re
import time

from .archive import ArchiveError, catalog_snapshot, number, request_bytes, tic_id
from ..catalog_targets import planet_catalog_key


TCE_SECTORS = 6


def canonical_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def candidates(name):
    """Resolve a TOI, TIC or validated LCO OBJECT label without choosing a planet."""
    if not isinstance(name, str) or not 3 <= len(name.strip()) <= 80:
        raise ValueError('Enter a TOI designation or TIC ID.')
    key = planet_catalog_key(name)
    if re.fullmatch(r'\d{1,13}', key):
        key = 'tic' + key
    toi = re.fullmatch(r'toi(\d+)(?:\.(\d{2}))?', key)
    tic = re.fullmatch(r'tic(\d+)(?:\.\d{2})?', key)
    if toi:
        identifier = str(int(toi[1]))
        expected = f'{identifier}.{toi[2]}' if toi[2] else None
        where = f"toi = '{expected}'" if expected else f"toipfx = {identifier}"
    else:
        expected = None
        if tic:
            identifier = tic_id(tic[1])
        else:
            from ..lco_host_catalog import archive_host, catalog
            _, hosts, _ = catalog()
            host = hosts.get(archive_host(name))
            aliases = [alias for alias in host['aliases'] if re.fullmatch(r'TIC \d+', alias)] if host else []
            if len(aliases) != 1:
                raise ValueError('Enter the exact TOI designation, for example TOI-7094.01.')
            identifier = tic_id(aliases[0])
            explicit = re.search(r'\bTOI[ _-]*(\d+\.\d{2})(?=\s|\)|$)', name, re.I)
            if explicit:
                expected = explicit[1]
        where = f"toi = '{expected}'" if expected else f'tid = {identifier}'
    query = f'select * from toi where {where}'
    url = 'https://exoplanetarchive.ipac.caltech.edu/TAP/sync'

    def load():
        rows = json.loads(request_bytes(url, params={'query': query, 'format': 'json'}))
        if not isinstance(rows, list) or len(rows) > 100 or not all(isinstance(row, dict) for row in rows):
            raise ArchiveError('NASA returned an unreadable candidate list.')
        return {'rows': rows, 'url': url, 'query': query, 'provider': 'NASA Exoplanet Archive'}

    snapshot = catalog_snapshot('candidate-investigations-v1:' + where, load)
    if snapshot.get('status') != 'checked':
        raise ArchiveError('NASA candidate lookup is temporarily unavailable. Retry shortly.')
    choices = []
    seen = set()
    for row in snapshot['rows']:
        designation = row.get('toi')
        if not isinstance(designation, str) or not re.fullmatch(r'\d+\.\d{2}', designation):
            raise ArchiveError('NASA returned an invalid candidate identity.')
        if expected and designation != expected or not toi and tic_id(row.get('tid')) != identifier:
            raise ArchiveError('NASA returned a different target. No candidate was selected.')
        if toi and not expected and designation.split('.')[0] != identifier:
            raise ArchiveError('NASA returned a different host. No candidate was selected.')
        if designation in seen:
            raise ArchiveError('NASA returned an ambiguous candidate identity.')
        seen.add(designation)
        disposition = str(row.get('tfopwg_disp') or '').upper()
        if disposition not in {'PC', 'APC'}:
            continue
        def point(field, minimum=None, maximum=None):
            if isinstance(row.get(field), bool):
                return None
            value = number(row.get(field))
            if row.get(field + 'lim') not in (None, 0) or value is None:
                return None
            return value if (minimum is None or value > minimum) and (maximum is None or value <= maximum) else None
        def uncertainty(field):
            values = [number(row.get(field + suffix)) for suffix in ('err1', 'err2')]
            error = max(map(abs, values)) if all(v is not None for v in values) else None
            return error if error is not None and error > 0 else None
        candidate = {'name': f'TOI-{designation}', 'tic': tic_id(row.get('tid')), 'disposition': disposition,
                     'period_days': point('pl_orbper', 0), 'epoch_bjd_tdb': point('pl_tranmid', 2400000),
                     'duration_hours': point('pl_trandurh', 0), 'depth_ppm': point('pl_trandep', 0, 1e6),
                     'period_error_days': uncertainty('pl_orbper'), 'epoch_error_days': uncertainty('pl_tranmid'),
                     'duration_error_hours': uncertainty('pl_trandurh'),
                     'ra': number(row.get('ra')), 'dec': number(row.get('dec')),
                     'time_reference': 'BJD_TDB',
                     'provenance': {'url': url, 'query': query, 'checked_at': snapshot['checked_at'],
                                    'row_sha256': hashlib.sha256(canonical_bytes(row)).hexdigest(), 'row': row}}
        if candidate['period_days'] and candidate['duration_hours'] and candidate['duration_hours'] >= 24 * candidate['period_days']:
            candidate['duration_hours'] = None
        candidate['missing'] = [field for field in ('period_days', 'epoch_bjd_tdb', 'duration_hours') if candidate[field] is None]
        for field, low, high in (('ra', 0, 360), ('dec', -90, 90)):
            if candidate[field] is not None and not low <= candidate[field] <= high:
                candidate[field] = None
        choices.append(candidate)
    if not choices:
        raise ValueError('No current TOI planet candidate matches this target. It may be confirmed, rejected, or absent from NASA’s TOI catalog.')
    return sorted(choices, key=lambda c: c['name'])


def ephemeris_fit(curves, candidate):
    """Period and epoch measured from the loaded sectors, for a catalog without usable uncertainties."""
    import numpy as np
    from .joint import POLICY, refine
    from .reports import json_numbers
    sectors = [{'time': c['time'], 'flux': c['flux'], 'error': c['error'], 'sector': int(c['metadata']['sector'])} for c in curves]
    seed = {'rank': 1, 'period_days': candidate['period_days'], 'epoch_btjd': candidate['epoch_btjd'],
            'duration_hours': candidate['duration_hours'], 'matches': []}
    try:
        value = refine(sectors, seed, max(float(np.ptp(c['time'])) for c in curves))
    except (ValueError, np.linalg.LinAlgError) as exc:
        value = {'rank': 1, 'status': 'unavailable', 'reason': str(exc)}
    return json_numbers({**value, 'policy': POLICY['version']})


def fitted_timing(candidate, curves, fit, origin):
    """Compare the catalog's transit times with ones measured by a joint fit."""
    best = fit.get('best') if fit.get('status') == 'refined' else None
    method = ('Joint trapezoid fit to the measured sectors (joint ephemeris policy); catalog transit times '
              'compared with the fitted ones in each sector, against a quarter of the duration.')
    if not best:
        reason = {'ambiguous': 'a joint fit cannot tell the period from an alias',
                  'insufficient': 'too few measured transits for a joint timing fit'}.get(fit.get('status'), 'a joint timing fit could not finish')
        return {'status': 'not_evaluated', 'sectors': [], 'method': method,
                'finding': f'{origin} publishes no usable timing uncertainties, and {reason}.'}
    period, epoch = candidate['period_days'], candidate['epoch_bjd_tdb'] - 2457000
    rows = []
    for curve in curves:
        middle = (float(curve['time'][0]) + float(curve['time'][-1])) / 2
        published = epoch + round((middle - epoch) / period) * period
        measured = best['epoch_btjd'] + round((published - best['epoch_btjd']) / best['period_days']) * best['period_days']
        rows.append({'sector': curve['metadata']['sector'], 'offset_minutes': (published - measured) * 1440})
    worst = max(abs(row['offset_minutes']) for row in rows) / 60
    error = best.get('period_error_days')
    precision = f' ± {error:.6f}' if error is not None else ''
    if worst < candidate['duration_hours'] / 4:
        return {'status': 'clear', 'sectors': rows, 'method': method, 'measured': {k: best.get(k) for k in ('period_days', 'epoch_btjd', 'period_error_days', 'epoch_error_days')},
                'finding': f'{origin} timing matches a joint fit to the measured sectors (P = {best["period_days"]:.6f}{precision} d).'}
    return {'status': 'concern', 'sectors': rows, 'method': method, 'measured': {k: best.get(k) for k in ('period_days', 'epoch_btjd', 'period_error_days', 'epoch_error_days')},
            'finding': f'{origin} transit times differ from the measured ones by up to {worst:.1f} h; depths measured at {origin} times may be too shallow.'}


def timing_assessment(candidate, curves, fit=None):
    """Approximate timing error assuming independent published period/epoch errors."""
    origin = 'SPOC' if candidate.get('source') == 'TCE' else 'Published'
    p_error, t_error = candidate.get('period_error_days'), candidate.get('epoch_error_days')
    if (p_error is None or t_error is None) and fit is not None:
        return fitted_timing(candidate, curves, fit, origin)
    rows = []
    for curve in curves:
        n = max(abs((float(t) - (candidate['epoch_bjd_tdb'] - 2457000)) / candidate['period_days']) for t in (curve['time'][0], curve['time'][-1]))
        error = math.hypot(t_error, n * p_error) if p_error is not None and t_error is not None else None
        rows.append({'sector': curve['metadata']['sector'], 'one_sigma_minutes': error * 1440 if error is not None else None})
    known = rows and all(row['one_sigma_minutes'] is not None for row in rows)
    clear = known and all(3 * row['one_sigma_minutes'] < candidate['duration_hours'] * 30 for row in rows)
    return {'status': 'clear' if clear else 'not_evaluated', 'sectors': rows,
            'finding': f'{origin} timing supports these measurements.' if clear else
                       f'{origin} timing uncertainties are unavailable.' if not known else
                       f'{origin} timing is too uncertain for a reliable fixed-time transit check.',
            'method': 'sigma(t)^2 = sigma(epoch)^2 + cycles^2 * sigma(period)^2; zero covariance assumed, not measured. Three sigma compared with half the transit duration.'}


def retain_identity(result, candidate):
    """A period match to another planet must not confirm the selected TOI."""
    seed = result['candidate_source']
    if seed.get('source') == 'TCE':
        # A SPOC detection has no catalog identity. Real TOI and planet matches
        # stay; SPOC detections, including this one, are not prior reports.
        kept = [m for m in candidate.get('matches', []) if m.get('source') != 'TCE']
        candidate['period_matches'] = [m for m in candidate.get('matches', []) if m.get('source') == 'TCE']
        candidate['matches'] = kept
        return
    key = planet_catalog_key(seed['name'])
    matches = [r for r in result.get('known', {}).get('signals', []) if planet_catalog_key(str(r.get('name', ''))) == key]
    candidate['period_matches'] = candidate.get('matches', [])
    candidate['matches'] = matches or [{'source': 'TOI', 'name': seed['name'], 'disposition': seed['disposition'], 'catalog_snapshot': True}]


def prepare(directory, request, progress):
    """Measure public light curves at published timing; never perform a blind search."""
    import numpy as np
    from .archive import host_products, recent_products, download_product, star_details, known_signals
    from .science import load_curve, detrend, candidate_mask, vet_signal
    from .cadence import write_curve
    from .reports import build_reports
    seed = request['catalog_candidate']
    (directory / 'catalog-candidate.json').write_bytes(canonical_bytes(seed))
    tic = seed['tic']
    candidate = {'rank': 1, 'period_days': seed['period_days'], 'epoch_bjd_tdb': seed['epoch_bjd_tdb'],
                 'epoch_btjd': seed['epoch_bjd_tdb'] - 2457000 if seed['epoch_bjd_tdb'] is not None else None,
                 'duration_hours': seed['duration_hours'], 'depth_ppm': seed['depth_ppm'], 'transits': 0,
                 'matches': [] if seed.get('source') == 'TCE' else [{'source': 'TOI', 'name': seed['name'], 'disposition': seed['disposition']}],
                 'vetting': {'status': 'not_evaluated', 'reason': 'Awaiting candidate measurements'}, 'figures': []}
    result = {'tic': tic, 'created_at': time.time(), 'candidate_source': seed, 'candidates': [candidate], 'star': {},
              'products': [], 'periodogram': [], 'figures': [], 'cadences': 0,
              'algorithm': ('Measurements at the SPOC TCE ephemeris; no period search' if seed.get('source') == 'TCE'
                            else 'Measurements at the published TOI ephemeris; no period search'),
              'options': {'mask_known': False, 'source': 'auto'}, 'input_errors': []}
    progress(5, 'Finding public TESS observations', 'finding')
    progress(6, 'Checking published candidate reports', 'catalogs')
    result['known'] = known_signals(tic)
    progress(7, 'Loading available stellar measurements', 'catalogs')
    try:
        result['star'] = star_details([tic]).get(tic, {})
    except ArchiveError as exc:
        result['stellar_error'] = str(exc)
    # NASA's position is tied to the selected TOI, not a nearest-star guess.
    for field in ('ra', 'dec'):
        if result['star'].get(field) is None and seed[field] is not None:
            result['star'][field] = seed[field]
    try:
        products = host_products(tic)
    except ArchiveError as exc:
        result.update(candidate_input_issue=str(exc), input_retryable=True)
        return result
    result['available_sectors'] = [int(p['sequence_number']) for p in products]
    # A TOI is checked for recurrence in the latest data; a SPOC TCE is first
    # re-measured where SPOC found it, so more of its sectors are included.
    selected = recent_products(products, TCE_SECTORS if seed.get('source') == 'TCE' else 2)
    selected_sectors = {int(p['sequence_number']) for p in selected}
    result['unexamined_sectors'] = [sector for sector in result['available_sectors'] if sector not in selected_sectors]
    if seed['missing'] or not selected:
        result['candidate_input_issue'] = ('Published transit timing is incomplete: ' + ', '.join(seed['missing']) + '.' if seed['missing']
                                           else 'No public TESS light curves are available for this candidate.')
        return result
    curves = []
    for index, product in enumerate(selected):
        progress(8 + index * 5, f'Loading TESS sector {product["sequence_number"]}', 'downloading')
        try:
            curves.append(load_curve(download_product(product), product, tic))
        except (ArchiveError, ValueError, OSError) as exc:
            result['input_errors'].append({'sector': int(product['sequence_number']), 'reason': str(exc)})
    if not curves:
        result.update(candidate_input_issue='The available TESS light curves could not be loaded. Retry the checks.', input_retryable=True)
        return result
    t, raw, flux, errors, sectors = (np.concatenate([curve[key] for curve in curves]) for key in ('time', 'raw', 'flux', 'error', 'sector'))
    order = np.argsort(t)
    t, raw, flux, errors, sectors = (value[order] for value in (t, raw, flux, errors, sectors))
    mask = candidate_mask(t, [candidate])
    trend = detrend(t, flux, sectors, 2., mask)
    candidate.update(vet_signal(t, flux / trend, errors / trend, sectors, seed['period_days'], candidate['epoch_btjd'], seed['duration_hours'] / 24, result['known']))
    retain_identity(result, candidate)
    fit = None
    if seed.get('period_error_days') is None or seed.get('epoch_error_days') is None:
        # Without published uncertainties, the transit times are measured instead.
        progress(17, 'Measuring the transit timing', 'vetting')
        fit = result['ephemeris_fit'] = ephemeris_fit(curves, candidate)
    columns = ['time_btjd', 'raw_normalized', 'corrected_normalized', 'detrended_normalized', 'flux_error', 'sector', 'included_in_search']
    result.update(products=[curve['metadata'] for curve in curves], cadences=len(t), span_days=float(t[-1] - t[0]), columns=columns,
                  catalog_timing=timing_assessment(seed, curves, fit))
    if result['input_errors']:
        result['input_retryable'] = True
    result['cadence_evidence'] = write_curve(directory, tic, columns, np.column_stack([t, raw, flux, flux / trend, errors / trend, sectors, np.ones(len(t))]),
                                            {'products': result['products'], 'candidate_source_sha256': request['source_hash']})
    progress(18, 'Checking the published transit signal', 'vetting')
    build_reports(directory, result)
    return result
