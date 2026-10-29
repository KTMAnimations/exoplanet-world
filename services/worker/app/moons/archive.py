"""Public catalogue discovery and streamed TESS inputs for the Moons survey.

Metadata is durable and small; FITS/normalised arrays are bounded disposable
cache objects. All hosts/sectors are inventoried without downloading their data.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import re
from urllib.parse import urlencode

from ..discovery.archive import ArchiveError, request_bytes, network_slot, archive_http_error
from ..discovery.network import session
from .store import canonical, identity

CATALOG_URL = 'https://exoplanetarchive.ipac.caltech.edu/TAP/sync'
MAST_URL = 'https://mast.stsci.edu/api/v0/invoke'
DOWNLOAD_URL = 'https://mast.stsci.edu/api/v0.1/Download/file'
PIPELINES = ('SPOC','TESS-SPOC','QLP')
MAX_PRODUCT_BYTES = 24*1024**2
DECODER_VERSION = 'moons-input-2'
FIELDS = (
    'pl_name','hostname','tic_id','ra','dec','pl_orbper','pl_orbpererr1','pl_orbpererr2',
    'pl_tranmid','pl_tranmiderr1','pl_tranmiderr2','pl_tranmid_systemref',
    'pl_trandur','pl_trandurerr1','pl_trandurerr2','pl_rade','pl_radeerr1','pl_radeerr2',
    'pl_bmasse','pl_bmasseerr1','pl_bmasseerr2','pl_bmassprov','pl_ratdor',
    'pl_ratdorerr1','pl_ratdorerr2','pl_ratror','pl_ratrorerr1','pl_ratrorerr2',
    'pl_imppar','pl_orbincl','pl_orbeccen','pl_orblper','st_rad','st_raderr1',
    'st_raderr2','st_mass','st_masserr1','st_masserr2','st_teff','st_logg','st_met','sy_tmag')
QUERY = 'select '+','.join(FIELDS)+' from pscomppars where tran_flag=1'


def number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError,TypeError):
        return None


def tic(value):
    match = re.fullmatch(r'(?:TIC\s*)?([0-9]{1,13})',str(value or '').strip(),re.I)
    return str(int(match[1])) if match and int(match[1])>0 else None


def catalogue_target(row, provenance):
    if not isinstance(row,dict) or not isinstance(row.get('pl_name'),str) or not row['pl_name'].strip():
        raise ArchiveError('The planet catalogue contains an invalid target.')
    name = row['pl_name'].strip()
    parameters = {field:row.get(field) if field in {'pl_tranmid_systemref','pl_bmassprov'} else number(row.get(field))
                  for field in FIELDS if field not in {'pl_name','hostname','tic_id'}}
    return {'id':identity({'catalogue':'NASA Exoplanet Archive','name':name}),
            'name':name, 'host':str(row.get('hostname') or name), 'tic':tic(row.get('tic_id')),
            'parameters':parameters, 'parameter_sha256':identity(parameters),
            'catalogue':provenance, 'coverage':{'state':'pending','products':[]},
            'assessment':{'state':'not-searched','reason':'Waiting for public TESS coverage.'}}


def refresh_catalogue(store, *, force=False):
    previous = store.get_meta('catalogue')
    if not force and previous and previous.get('kepler_names') and store.clock()-previous['checked_at'] < 86400:
        return previous
    content = request_bytes(CATALOG_URL,params={'query':QUERY,'format':'json'},max_bytes=16*1024**2)
    try:
        rows = json.loads(content)
    except (ValueError,UnicodeError) as error:
        raise ArchiveError('The planet catalogue response could not be read.') from error
    if not isinstance(rows,list) or not rows or len(rows)>100_000:
        raise ArchiveError('Unexpected planet catalogue size.')
    provenance = {'provider':'NASA Exoplanet Archive','url':CATALOG_URL,'query':QUERY,
                  'sha256':hashlib.sha256(content).hexdigest(),'checked_at':store.clock(), 'count':len(rows)}
    from . import kepler
    names, name_source = kepler.names(CATALOG_URL)
    provenance['kepler_names'] = name_source
    targets = [{**catalogue_target(row,provenance), 'kepid': names.get(row['pl_name'])} for row in rows]
    # Never destroy previous results or coverage during a catalogue refresh.
    for target in targets:
        try:
            old = store.target(target['id'])
            target['coverage'] = old['coverage']
            target['assessment'] = old['assessment']
            if old.get('eligibility') and old['parameter_sha256']==target['parameter_sha256']:
                target['eligibility']=old['eligibility']
            if old['parameter_sha256'] != target['parameter_sha256']:
                target['assessment'] = {**old['assessment'],'parameters_changed':True}
        except KeyError:
            pass
    store.upsert_targets(targets)
    store.set_meta('catalogue',provenance)
    return provenance


def valid_product(row, expected_tic):
    if row.get('mission') == 'Kepler':
        from .kepler import valid_product as valid_kepler
        return valid_kepler(row, expected_tic)
    uri = str(row.get('dataURL',''))
    return (row.get('provenance_name') in PIPELINES and tic(row.get('target_name'))==expected_tic
            and re.fullmatch(r'mast:(?:TESS/product|HLSP/(?:qlp|tess-spoc))/[A-Za-z0-9_./-]+',uri) is not None
            and '..' not in uri and uri.endswith(('_lc.fits','_llc.fits','_fast-lc.fits'))
            and number(row.get('sequence_number')) is not None
            and int(row['sequence_number'])==float(row['sequence_number']) and int(row['sequence_number'])>0)


def select_products(rows, expected_tic):
    """One primary pipeline/cadence per sector; alternatives remain provenance."""
    expected_tic = tic(expected_tic)
    if not expected_tic:
        raise ValueError('A valid TIC identity is required.')
    grouped = {}
    for row in rows:
        if valid_product(row,expected_tic):
            grouped.setdefault(int(row['sequence_number']),[]).append(row)
    def rank(row):
        version = re.search(r'_v(\d+)_',row['dataURL'])
        return (PIPELINES.index(row['provenance_name']),-(int(version[1]) if version else 0),
                number(row.get('t_exptime')) or 1e9,-(number(row.get('obsid')) or 0))
    products = []
    for sector,options in sorted(grouped.items()):
        ordered = sorted(options,key=rank)
        selected = dict(ordered[0])
        selected['sequence_number'] = sector
        selected['product_key'] = identity({k:selected.get(k) for k in
            ('dataURL','obsid','sequence_number','provenance_name','t_exptime')})
        selected['alternatives'] = [{k:r.get(k) for k in
            ('dataURL','obsid','sequence_number','provenance_name','t_exptime')} for r in ordered[1:]]
        products.append(selected)
    return products


def coverage(store, expected_tic, *, force=False):
    expected_tic = tic(expected_tic)
    if not expected_tic:
        return {'state':'identity-needed','products':[], 'reason':'Catalogue TIC identity is missing; coordinate matching is required.'}
    name = 'coverage:'+expected_tic
    previous = store.get_meta(name)
    if not force and previous and store.clock()-previous['checked_at'] < 86400:
        return previous
    rows = []
    page = 1
    while True:
        query = {'service':'Mast.Caom.Filtered','format':'json','pagesize':1000,'page':page,
                 'params':{'columns':'obsid,target_name,sequence_number,provenance_name,t_exptime,dataURL,t_min,t_max',
                           'filters':[{'paramName':'provenance_name','values':list(PIPELINES)},
                                      {'paramName':'target_name','values':[expected_tic]}]}}
        data = json.loads(request_bytes(MAST_URL,data={'request':canonical(query)}))
        if data.get('status')!='COMPLETE' or not isinstance(data.get('data'),list):
            raise ArchiveError('TESS coverage could not be completely retrieved. Retry later.')
        rows.extend(data['data'])
        pages = int(data.get('paging',{}).get('pagesFiltered',1))
        if page>=pages:
            break
        page += 1
        if page>100:
            raise ArchiveError('TESS coverage exceeds the metadata budget; the inventory is incomplete.')
    products = select_products(rows,expected_tic)
    result = {'state':'available' if products else 'no-public-light-curves','tic':expected_tic,
              'checked_at':store.clock(),'products':products,'metadata_sha256':identity(rows),
              'selection':'SPOC, TESS-SPOC, then QLP; latest version then shortest cadence; one primary per sector',
              'scope':'Public pipeline light curves matched by TIC; no pixel extraction or usable-transit claim.'}
    store.set_meta(name,result)
    return result


def cached_product(cache, identifier):
    try:
        with cache.open(identifier) as (_, metadata, _):
            return {'state':'ready','key':identifier,'bytes':metadata['bytes'],'sha256':metadata['sha256']}
    except FileNotFoundError:
        return None


def download(cache, product):
    expected_tic = tic(product.get('target_name'))
    if not expected_tic or not valid_product(product,expected_tic):
        raise ArchiveError('Unsupported public TESS product.')
    identifier = identity({k:product.get(k) for k in
        ('dataURL','obsid','sequence_number','provenance_name','t_exptime')})
    if product.get('product_key') not in (None,identifier):
        raise ArchiveError('Product identity changed.')
    ready = cached_product(cache,identifier)
    if ready:return ready
    # Waiting for the shared network allowance must not consume a cache lease.
    # Reserve only once a transfer can begin, then recheck concurrent downloads.
    with network_slot():
        reservation = cache.reserve(identifier,MAX_PRODUCT_BYTES)
        if reservation['state']!='download':return reservation
        try:
            with session().get(DOWNLOAD_URL,params={'uri':product['dataURL']},stream=True,
                               timeout=(8,35),headers={'User-Agent':'ExoplanetWorld/1.0 (Moons survey)'}) as response:
                if response.status_code>=400:
                    raise archive_http_error(response,DOWNLOAD_URL)
                length = response.headers.get('Content-Length')
                if length and int(length)>MAX_PRODUCT_BYTES:
                    raise ArchiveError('This light curve exceeds the per-product download budget.')
                return cache.install(reservation,response.iter_content(128*1024))
        except BaseException:
            cache.abandon(reservation)
            raise


def normalised_key(product):
    return identity({'decoder':DECODER_VERSION,'product':product['product_key']})


def prepare_product(cache, product):
    """One sector per bounded NPZ. Joint analysis consumes all sector batches."""
    import numpy as np
    from astropy.io import fits
    from ..discovery.science import load_curve
    normalized = normalised_key(product)
    rejected = cache.store.get_meta('input-rejection:'+normalized)
    if rejected:
        raise ArchiveError(rejected['reason'], failure_kind='data_quality')
    ready = cached_product(cache,normalized)
    if ready:return ready
    raw = download(cache,product)
    if raw['state']=='waiting':return {'state':'waiting','key':normalized,'retry_after':2}
    # Pin the FITS file before reserving decoding space. No normalized-input
    # reservation can expire while a long upstream network wait is in progress.
    with cache.open(raw['key']) as (_,metadata,_renew):
        prepared = cache.reserve(normalized,16*1024**2)
        if prepared['state']!='download':return prepared
        try:
            if product.get('mission') == 'Kepler':
                from .kepler import decode
                curve = decode(cache.path(raw['key']), product)
            else:
                curve = load_curve(cache.path(raw['key']),product,tic(product['target_name']))
            with fits.open(cache.path(raw['key']),memmap=False) as hdus:
                raw_available = 'SAP_FLUX' in hdus[1].columns.names
                header = hdus[1].header
                reference = float(header.get('BJDREFI', hdus[0].header.get('BJDREFI', 2457000))) + float(header.get('BJDREFF', hdus[0].header.get('BJDREFF', 0)))
                observed = np.asarray(hdus[1].data['TIME'], float) + (reference-2457000.)
                observed = np.unique(observed[np.isfinite(observed)])
            info = {**curve['metadata'],'decoder':DECODER_VERSION,'product':product,
                    'raw_sha256':metadata['sha256'],'time_system':'BTJD = BJD_TDB - 2457000',
                    'mission':product.get('mission') or 'TESS',
                    'exposure_seconds':curve['metadata'].get('exposure_seconds') or number(product.get('t_exptime')),
                    'raw_flux_available':raw_available}
            arrays = {name:curve[name] for name in ('time','flux','raw','error','sector')}
            arrays['observed_time'] = observed
            arrays['metadata'] = np.asarray(canonical(info))
            output = io.BytesIO()
            np.savez_compressed(output,**arrays)
            view = output.getbuffer()
            return cache.install(prepared,(view[i:i+128*1024] for i in range(0,len(view),128*1024)))
        except BaseException as error:
            cache.abandon(prepared)
            if isinstance(error, ArchiveError) and error.failure_kind == 'data_quality':
                cache.store.set_meta('input-rejection:'+normalized, {
                    'reason':str(error)[:500], 'raw_sha256':metadata['sha256'],
                    'product_key':product['product_key'], 'decoder':DECODER_VERSION,
                    'at':cache.store.clock()})
            raise


def product_url(product):
    return DOWNLOAD_URL+'?'+urlencode({'uri':product['dataURL']})
