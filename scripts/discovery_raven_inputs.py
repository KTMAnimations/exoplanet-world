"""Input and catalog transport contracts for the optional native RAVEN runner."""
from pathlib import Path
from contextlib import contextmanager
import hashlib
import json
import math
import re
import warnings

REVISION = '3c338157e0c3168aa8af861b45b88a042203ecac'
VIZIER_MIRRORS = ('vizier.cds.unistra.fr', 'vizier.cfa.harvard.edu')
FEATURE_DOMAIN_POLICY = 'raven-simulated-planet-radius-1'


def assess_feature_domains(rows, features):
    """Do not use extrapolation beyond the released planet training radii.

    The native fitted `prad` feature supplies the implied radius, not a catalog
    label. Table 1 and section 4.4 of arXiv:2509.17645 define the 1–16 Earth-radius
    training range and document failures above it. Unsupported or missing
    measurements remain in the output and never become nonplanet verdicts.
    """
    expected = {row['native_candidate'] for row in rows}
    if len(expected) != len(rows) or set(features) != expected:
        raise ValueError('Missing, duplicate or unexpected native feature identities')
    for row in rows:
        if row['state'] != 'pending':
            raise ValueError('Feature-domain checks require pending native candidates')
    for row in rows:
        value = features[row['native_candidate']].get('prad')
        try:
            radius = float(value) if not isinstance(value, bool) else float('nan')
        except (ValueError, TypeError):
            radius = float('nan')
        measured = math.isfinite(radius) and radius > 0
        supported = measured and 1 <= radius <= 16
        row['model_domain'] = {'policy': FEATURE_DOMAIN_POLICY,
            'implied_radius_earth': radius if measured else None,
            'training_radius_earth': [1, 16], 'supported': supported if measured else None}
        if not measured:
            row.update(state='incomplete', reason='missing_native_radius_feature')
        elif not supported:
            row.update(state='unsupported', reason='radius_outside_released_model_training_domain')


@contextmanager
def vizier_mirror(native, server):
    """Change only the official VizieR endpoint; retain native query semantics."""
    if server is None:
        yield
        return
    if server not in VIZIER_MIRRORS:
        raise ValueError('Unsupported VizieR mirror')
    previous = native.Vizier.VIZIER_SERVER
    native.Vizier.VIZIER_SERVER = server
    try:
        yield
    finally:
        native.Vizier.VIZIER_SERVER = previous


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def validate_posteriors(result):
    required = {'EB', 'HEB', 'BEB', 'HTP', 'NTP', 'NEB', 'NHEB', 'NSFP', 'RAVEN'}
    if not required <= result.keys():
        raise ValueError(f'Missing posterior scenario: {sorted(required - result.keys())}')
    values = {name: float(result[name]) for name in required}
    invalid = sorted(name for name, value in values.items()
                     if not math.isfinite(value) or not 0 <= value <= 1)
    if invalid:
        raise ValueError(f'Invalid or incomplete posterior scenario: {invalid}')
    return values


def assess_posteriors(rows, results):
    """Preserve later valid candidates when another native posterior is missing.

    Incomplete rows never get a planet probability. The caller must still report
    the overall run as incomplete; independent candidates retain their results.
    """
    selected = [row for row in rows if row['state'] == 'pending']
    expected = {row['native_candidate'] for row in selected}
    if set(results) - expected:
        raise ValueError('Unexpected native posterior identities')
    incomplete = []
    for row in selected:
        result = results.get(row['native_candidate'])
        try:
            if result is None:
                raise ValueError('Missing native posterior row')
            checked = validate_posteriors(result)
        except (ValueError, TypeError) as exc:
            row.update(state='incomplete', reason='incomplete_native_posterior', error=str(exc))
            incomplete.append(row['id'])
        else:
            row.update(state='assessed', result=checked)
    return incomplete


def verify_release(source, receipts):
    """Verify previously acquired official assets before importing their code."""
    source = Path(source).resolve()
    files = {}
    for path in receipts:
        receipt = json.loads(Path(path).read_text())
        if receipt['revision'] != REVISION:
            raise ValueError('Unsupported RAVEN release')
        for row in receipt['files']:
            name = row['path']
            resolved = (source / name).resolve()
            if not resolved.is_relative_to(source):
                raise ValueError('Asset path escapes release directory')
            if name in files and files[name] != row['sha256']:
                raise ValueError('Conflicting asset receipts')
            if sha(resolved) != row['sha256']:
                raise ValueError(f'RAVEN asset hash mismatch: {name}')
            files[name] = row['sha256']
    required = {'CandidateSet/CandidateSet.py', 'CandidateSet/ML_Classification.py',
                'CandidateSet/utils.py', 'Priors/priorutils.py', 'Priors/hsu19_occrates.txt',
                'Input/SPOC_sectors.csv', 'TrainingSet/Output/detection_factors_New.csv'}
    for scenario in ('EB', 'TRIPLE', 'BEB', 'PIB', 'NPLA', 'NEB', 'NTRIPLE', 'NSFP'):
        for suffix in ('_New_GP.pt', '_New_XGB.json', '_New_transformer.pkl',
                       '_SOM_New.txt', '_SOM_proportions_New.npy'):
            required.add(f'TrainingSet/Output/PLA-{scenario}{suffix}')
    if not required <= files.keys():
        raise ValueError('Missing required release assets')
    for folder in ('CandidateSet', 'Features', 'Priors', 'TrainingSet'):
        for path in (source / folder).rglob('*.py'):
            if path.relative_to(source).as_posix() not in files:
                raise ValueError(f'Unreceipted RAVEN source: {path}')
    return files


def validate_manifest(manifest):
    """Keep unsupported proposals in the result; never silently filter them."""
    if manifest.get('schema') != 1 or not re.fullmatch(r'[1-9][0-9]*', str(manifest['tic'])):
        raise ValueError('Expected schema 1 and a positive TIC identity')
    if manifest.get('proposal_origin') not in ('blind_search', 'catalogue_ephemeris'):
        raise ValueError('Declare blind_search or catalogue_ephemeris proposal origin')
    if not manifest.get('candidates'):
        raise ValueError('No candidates supplied')
    identities = set()
    rows = []
    for number, candidate in enumerate(manifest['candidates'], 1):
        identity = candidate['id']
        if not isinstance(identity, str) or not identity or identity in identities:
            raise ValueError('Candidate identities must be unique nonempty strings')
        identities.add(identity)
        values = [float(candidate[k]) for k in
                  ('period_days', 'epoch_bjd_tdb', 'duration_days', 'depth_ppm')]
        period, epoch, duration, depth = values
        if not all(math.isfinite(v) for v in values):
            raise ValueError(f'Nonfinite candidate inputs: {identity}')
        if not (period > 0 and epoch > 2457000 and 0 < duration < period and 0 < depth < 1e6):
            raise ValueError(f'Invalid candidate units or physical domain: {identity}')
        reason = None
        if not .5 <= period <= 16:
            reason = 'period_outside_released_model_domain'
        elif depth < 300:
            reason = 'depth_below_released_model_domain'
        rows.append({'id': identity, 'native_candidate': number,
                     'state': 'unsupported' if reason else 'pending', 'reason': reason,
                     'per': period, 't0': epoch, 'tdur': duration, 'depth': depth})
    return rows


def validate_lightcurves(manifest):
    from astropy.io import fits
    rows = []
    seen = set()
    for item in manifest.get('lightcurves', []):
        path = Path(item['path']).resolve()
        if sha(path) != item['sha256']:
            raise ValueError(f'Light-curve hash mismatch: {path}')
        with fits.open(path, memmap=False) as hdus:
            header, table = hdus[0].header, hdus[1]
            tic, sector = int(header['TICID']), int(header['SECTOR'])
            if tic != int(manifest['tic']) or sector in seen:
                raise ValueError('Wrong TIC or duplicate sector')
            name = f'hlsp_tess-spoc_tess_phot_{tic:016}-s{sector:04}_tess_v1_lc.fits'
            if path.name != name or not 1 <= sector <= 55:
                raise ValueError('Expected released-domain TESS-SPOC FFI product, sectors 1–55')
            columns = {'TIME', 'PDCSAP_FLUX', 'PDCSAP_FLUX_ERR', 'MOM_CENTR1', 'MOM_CENTR2'}
            if not columns <= set(table.columns.names) or len(hdus) < 3 or hdus[2].data is None:
                raise ValueError('Missing real flux, centroid or aperture data')
            if (table.header.get('TIMESYS') != 'TDB' or
                    table.header.get('BJDREFI', 0) + table.header.get('BJDREFF', 0) != 2457000 or
                    table.header.get('TIMEDEL', 0) < 600 / 86400 - 1e-10):
                raise ValueError('Unsupported cadence or time convention')
            camera, ccd = int(header['CAMERA']), int(header['CCD'])
        seen.add(sector)
        rows.append({**item, 'path': str(path), 'sector': sector, 'camera': camera, 'ccd': ccd})
    if not rows:
        raise ValueError('No TESS-SPOC light curves supplied')
    return rows


class TicConeTransport:
    """Resolve an exact TIC ID, then use the native MAST coordinate cone API.

    This replaces only name resolution. The full returned table and native
    RAVEN column processing are retained. Existing cache entries are immutable.
    """
    def __init__(self, cache, *, catalogs=None, mast=None):
        from astroquery.mast import Catalogs, Mast
        self.catalogs = catalogs or Catalogs
        self.mast = mast or Mast
        self.cache = Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.receipts = {}

    def __call__(self, name, *, catalog, radius, **kwargs):
        import astropy.units as u
        from astropy.coordinates import SkyCoord
        from astropy.table import Table
        from astroquery.exceptions import MaxResultsWarning
        match = re.fullmatch(r'TIC ([1-9][0-9]*)', name)
        if not match or catalog != 'Tic' or kwargs or radius.to_value(u.arcsec) != 168:
            raise ValueError('Unexpected native TIC query')
        tic = match.group(1)
        receipt_path = self.cache / f'{tic}.json'
        path = self.cache / f'{tic}.ecsv'
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text())
            if (receipt['tic'] != tic or receipt['radius_arcsec'] != 168 or
                    sha(path) != receipt['sha256']):
                raise ValueError('Cached TIC cone identity or hash mismatch')
            table = Table.read(path, format='ascii.ecsv')
        else:
            with warnings.catch_warnings():
                warnings.simplefilter('error', MaxResultsWarning)
                target = self.mast.service_request('Mast.Catalogs.Filtered.Tic', {
                    'columns': 'ID,ra,dec', 'filters': [{'paramName': 'ID', 'values': [tic]}]})
                if len(target) != 1 or str(target['ID'][0]) != tic:
                    raise ValueError('Exact TIC identity lookup was missing or ambiguous')
                ra, dec = float(target['ra'][0]), float(target['dec'][0])
                if not (math.isfinite(ra) and math.isfinite(dec)):
                    raise ValueError('Missing TIC coordinates')
                table = self.catalogs.query_region(SkyCoord(ra, dec, unit='deg'),
                                                   catalog='Tic', radius=radius)
            if tic not in [str(v) for v in table['ID']]:
                raise ValueError('Target missing from TIC cone')
            temporary = path.with_suffix('.tmp.ecsv')
            table.write(temporary, format='ascii.ecsv', overwrite=True)
            temporary.replace(path)
            receipt = {'tic': tic, 'radius_arcsec': 168, 'ra': ra, 'dec': dec,
                       'sha256': sha(path), 'rows': len(table),
                       'service': 'Mast.Catalogs.Filtered.Tic + Catalogs.query_region'}
            save(receipt_path, receipt)
        if tic not in [str(v) for v in table['ID']] or len(table) != receipt['rows']:
            raise ValueError('Incomplete cached TIC cone')
        self.receipts[tic] = receipt
        return table


def validate_gaia_crossmatch(table, dr2_id, dr3_id):
    """Require an unambiguous official correspondence in both directions."""
    def identity(value):
        text = str(value)
        if not re.fullmatch(r'[1-9][0-9]*', text):
            raise ValueError('Invalid Gaia identifier')
        return int(text)

    dr2_id, dr3_id = identity(dr2_id), identity(dr3_id)
    if len(table) != 1:
        raise ValueError('Gaia release correspondence is missing or ambiguous')
    row = table[0]
    if (identity(row['dr2_source_id']) != dr2_id or identity(row['dr3_source_id']) != dr3_id):
        raise ValueError('Gaia release correspondence does not match native sources')
    if not all(math.isfinite(float(row[key])) for key in ('angular_distance', 'magnitude_difference')):
        raise ValueError('Incomplete Gaia correspondence measurements')


class GaiaCrossmatch:
    """Attest the release's single-neighbour DR3 fallback without changing it.

The upstream fallback already uses the DR3 measurements. Preserve those values
and its flag; accept its identity only when Gaia's official DR2-neighbourhood
table gives an unambiguous correspondence in both directions.
"""
    def __init__(self, cache, *, gaia=None):
        self.cache = Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.gaia = gaia
        self.receipts = {}

    def verify(self, tic, source, native):
        import astropy.units as u
        from astropy.table import Table
        if source.Gaia_dr3_flag != 'dr2_dr3_mis' or source.no_gaia_id != 0:
            raise ValueError('No eligible native Gaia fallback')
        tic = str(tic)
        if not re.fullmatch(r'[1-9][0-9]*', tic):
            raise ValueError('Invalid TIC identifier')
        neighbours = native.query_tic_by_id(int(tic), 168 * u.arcsec)
        target = neighbours.loc[neighbours['ticid'] == int(tic)]
        if len(target) != 1:
            raise ValueError('Missing or ambiguous native TIC target')
        target = target.iloc[0]
        dr2_id = str(target['Gaia_id'])
        dr3 = native.query_Gaia_by_coords(int(tic), target['ra'], target['dec'], 1 * u.arcsec)
        if len(dr3) != 1:
            raise ValueError('Native Gaia fallback is not a unique nearby source')
        dr3_id = str(dr3.index[0])
        if not all(re.fullmatch(r'[1-9][0-9]*', value) for value in (dr2_id, dr3_id)):
            raise ValueError('Invalid Gaia identifier')
        row = dr3.iloc[0]
        measured = {'ruwe': float(row['RUWE']), 'bp_rp': float(row['BP-RP']),
                    'Gmag': float(row['Gmag']), 'dist': 1000 / float(row['Plx'])}
        if any(not math.isfinite(value) or value != float(getattr(source, key))
               for key, value in measured.items()):
            raise ValueError('Gaia fallback measurements changed')
        query = ('SELECT dr2_source_id, dr3_source_id, angular_distance, magnitude_difference, '
                 'proper_motion_propagation FROM gaiadr3.dr2_neighbourhood '
                 f'WHERE dr2_source_id = {dr2_id} OR dr3_source_id = {dr3_id}')
        path = self.cache / f'{tic}.ecsv'
        receipt_path = self.cache / f'{tic}.json'
        identity = {'tic': tic, 'dr2_id': dr2_id, 'dr3_id': dr3_id, 'query': query,
                    'native_measurements': measured, 'native_flag': source.Gaia_dr3_flag}
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text())
            if any(receipt.get(key) != value for key, value in identity.items()) or sha(path) != receipt['sha256']:
                raise ValueError('Gaia correspondence receipt changed')
            correspondence = Table.read(path, format='ascii.ecsv')
        else:
            if self.gaia is None:
                from astroquery.gaia import Gaia
                self.gaia = Gaia
            correspondence = self.gaia.launch_job(query).get_results()
            validate_gaia_crossmatch(correspondence, dr2_id, dr3_id)
            temporary = path.with_suffix('.tmp.ecsv')
            correspondence.write(temporary, format='ascii.ecsv', overwrite=True)
            temporary.replace(path)
            receipt = {**identity, 'sha256': sha(path), 'state': 'verified_release_crossmatch'}
            save(receipt_path, receipt)
        validate_gaia_crossmatch(correspondence, dr2_id, dr3_id)
        self.receipts[tic] = receipt
        return receipt
