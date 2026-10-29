"""Original Kepler DR25 quarter light curves, identified by the archive KIC map.

Long cadence is the primary, complete-quarter product. Monthly short cadence
alternatives remain in the inventory; overlapping extractions are not counted
as independent observations. No bulk tarballs or pixels are downloaded.
"""
import json
import re
import hashlib

from .store import identity, canonical
from ..discovery.archive import ArchiveError, request_bytes

MAST = 'https://mast.stsci.edu/api/v0/invoke'
NAMES_QUERY = 'select kepid,pl_name,kepler_name from keplernames'


def kic(value):
    match = re.fullmatch(r'(?:KIC\s*|kplr)?(\d{1,9})', str(value or '').strip(), re.I)
    return str(int(match[1])) if match and int(match[1]) > 0 else None


def names(catalogue_url):
    content = request_bytes(catalogue_url, params={'query': NAMES_QUERY, 'format': 'json'}, max_bytes=4*1024**2)
    rows = json.loads(content)
    if not isinstance(rows, list) or not rows:
        raise ArchiveError('The Kepler identity catalogue is incomplete.')
    mapping = {}
    for row in rows:
        identifier = kic(row.get('kepid'))
        for name in (row.get('pl_name'), row.get('kepler_name')):
            if identifier and name:
                if name in mapping and mapping[name] != identifier:
                    raise ArchiveError('A planet has ambiguous Kepler identities.')
                mapping[name] = identifier
    return mapping, {'query': NAMES_QUERY, 'sha256': hashlib.sha256(content).hexdigest()}


def query(service, params):
    rows = []
    for page in range(1, 101):
        payload = {'service': service, 'format': 'json', 'pagesize': 1000, 'page': page, 'params': params}
        data = json.loads(request_bytes(MAST, data={'request': canonical(payload)}))
        if data.get('status') != 'COMPLETE' or not isinstance(data.get('data'), list):
            raise ArchiveError('Kepler metadata could not be completely retrieved.')
        rows.extend(data['data'])
        if page >= int(data.get('paging', {}).get('pagesFiltered', 1)):
            return rows
    raise ArchiveError('Kepler metadata exceeds the per-target inventory budget.')


def valid_product(product, expected):
    identifier = kic(expected)
    if not identifier or product.get('mission') != 'Kepler' or kic(product.get('target_name')) != identifier:
        return False
    quarter = product.get('quarter')
    uri = product.get('dataURL', '')
    return (isinstance(quarter, int) and 0 <= quarter <= 17 and product.get('sequence_number') == -quarter-1
            and product.get('provenance_name') == 'Kepler' and re.fullmatch(
                rf'mast:KEPLER/url/missions/kepler/lightcurves/\d{{4}}/{int(identifier):09d}/kplr{int(identifier):09d}-\d{{13}}_llc\.fits', uri) is not None)


def coverage(store, identifier, *, force=False):
    identifier = kic(identifier)
    if not identifier:
        return {'state': 'identity-needed', 'products': []}
    previous = store.get_meta('kepler-coverage:'+identifier)
    if not force and previous and store.clock()-previous['checked_at'] < 86400:
        return previous
    observations = query('Mast.Caom.Filtered', {'columns': 'obsid,target_name', 'filters': [
        {'paramName': 'obs_collection', 'values': ['Kepler']},
        {'paramName': 'target_name', 'values': [f'kplr{int(identifier):09d}']}]})
    ids = sorted({str(row['obsid']) for row in observations if kic(row.get('target_name')) == identifier})
    rows = query('Mast.Caom.Products', {'obsid': ','.join(ids)}) if ids else []
    groups = {}
    for row in rows:
        match = re.search(r'\bQ(\d+)\b', row.get('description', ''))
        uri = row.get('dataURI', '')
        if not match or row.get('productSubGroupDescription') not in ('LLC', 'SLC') or not uri.endswith(('_llc.fits', '_slc.fits')):
            continue
        if f'/kplr{int(identifier):09d}-' not in uri:
            continue
        quarter = int(match[1])
        if 0 <= quarter <= 17:
            groups.setdefault(quarter, {})[uri] = row
    products = []
    for quarter, unique in sorted(groups.items()):
        options = sorted(unique.values(), key=lambda row: row['dataURI'])
        primary = [row for row in options if row['productSubGroupDescription'] == 'LLC']
        if len(primary) != 1:
            raise ArchiveError('Kepler quarter does not have one unambiguous DR25 long-cadence product.')
        row = primary[0]
        product = {'mission': 'Kepler', 'quarter': quarter, 'sequence_number': -quarter-1,
            'target_name': identifier, 'provenance_name': 'Kepler', 'obsid': row['obsID'],
            'dataURL': row['dataURI'], 't_exptime': 1765.5, 't_min': None, 't_max': None}
        if not valid_product(product, identifier):
            raise ArchiveError('Kepler product identity is invalid.')
        product['product_key'] = identity({key: product.get(key) for key in
            ('dataURL', 'obsid', 'sequence_number', 'provenance_name', 't_exptime')})
        product['alternatives'] = [{'dataURL': item['dataURI'], 'cadence': 'short', 'quarter': quarter}
                                   for item in options if item['productSubGroupDescription'] == 'SLC']
        products.append(product)
    result = {'state': 'available' if products else 'no-public-light-curves', 'kepid': identifier,
        'checked_at': store.clock(), 'products': products, 'metadata_sha256': identity(rows),
        'selection': 'Kepler DR25 long cadence, one complete-quarter primary; monthly short cadence retained as alternatives.'}
    store.set_meta('kepler-coverage:'+identifier, result)
    return result


def decode(path, product):
    import numpy as np
    from astropy.io import fits
    with fits.open(path, memmap=False) as hdus:
        primary, header, table = hdus[0].header, hdus[1].header, hdus[1].data
        if kic(primary.get('KEPLERID')) != kic(product['target_name']) or primary.get('QUARTER') != product['quarter']:
            raise ArchiveError('The Kepler file does not match its KIC and quarter.')
        if header.get('TIMESYS', primary.get('TIMESYS', '')).upper() != 'TDB' or header.get('TIMEUNIT', 'd') != 'd':
            raise ArchiveError('The Kepler time standard is unsupported.')
        required = {'TIME', 'PDCSAP_FLUX', 'PDCSAP_FLUX_ERR', 'SAP_FLUX', 'SAP_QUALITY'}
        if not required.issubset(table.names):
            raise ArchiveError('The Kepler file lacks required corrected photometry or quality data.')
        reference = header.get('BJDREFI', primary.get('BJDREFI'))
        if reference is None:
            raise ArchiveError('The Kepler BJD reference is missing.')
        reference = float(reference) + float(header.get('BJDREFF', primary.get('BJDREFF', 0)))
        exposure = float(header.get('TIMEDEL', 0))*86400
        if not 0 < exposure <= 3600 or not np.isfinite(reference):
            raise ArchiveError('The Kepler exposure duration or time reference is invalid.')
        time = np.asarray(table['TIME'], float) + (reference-2457000.)
        observed = np.unique(time[np.isfinite(time)])
        flux, raw, error = (np.asarray(table[name], float) for name in ('PDCSAP_FLUX', 'SAP_FLUX', 'PDCSAP_FLUX_ERR'))
        keep = np.isfinite(time) & np.isfinite(flux) & (flux > 0) & (np.asarray(table['SAP_QUALITY']) == 0)
        arrays = [a[keep] for a in (time, flux, raw, error)]
        order = np.argsort(arrays[0]); arrays = [a[order] for a in arrays]
        unique = np.r_[True, np.diff(arrays[0]) > 0] if len(arrays[0]) else np.zeros(0, bool)
        time, flux, raw, error = (a[unique] for a in arrays)
        if len(time) < 200:
            raise ArchiveError('Fewer than 200 usable Kepler cadences remain.', failure_kind='data_quality')
        norm = float(np.median(flux)); flux, error = flux/norm, error/norm
        raw_norm = float(np.nanmedian(raw)); raw = raw/raw_norm if np.isfinite(raw_norm) and raw_norm > 0 else flux.copy()
        sigma = max(float(np.nanmedian(np.abs(np.diff(flux)-np.nanmedian(np.diff(flux))))*1.4826/2**.5), 1e-7)
        estimated = int(np.sum(~np.isfinite(error) | (error <= 0)))
        error = np.where(np.isfinite(error) & (error > 0), np.maximum(error, sigma*.25), sigma)
        sector = int(product['sequence_number'])
        metadata = {'mission': 'Kepler', 'quarter': product['quarter'], 'sector': sector, 'pipeline': 'Kepler',
            'uri': product['dataURL'], 'obsid': str(product['obsid']), 'flux_column': 'PDCSAP_FLUX',
            'quality': 'SAP_QUALITY == 0', 'input_cadences': len(table), 'retained_cadences': len(time),
            'estimated_errors': estimated, 'cadence_seconds': float(np.median(np.diff(time))*86400),
            'exposure_seconds': exposure, 'integration_convention': 'Uniform integration over the coadded TIMEDEL cadence.',
            'source_time_reference_bjd': reference, 'source_time_system': 'BKJD (BJD_TDB - 2454833)',
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'crowdsap': float(header['CROWDSAP']) if 'CROWDSAP' in header else None}
        return {'time': time, 'flux': flux, 'raw': raw, 'error': error, 'sector': np.full(len(time), sector),
                'observed_time': observed, 'metadata': metadata}
