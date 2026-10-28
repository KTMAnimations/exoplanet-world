"""Versioned published-candidate snapshots; missing coverage is never novelty.

RAVEN's author-deposited tables, T16 publisher tables and the LEO publisher/CDS
catalog are acquired automatically. Additional published CSV releases can be registered in a local operator manifest
with explicit column/epoch units and an expected SHA-256. No paper abstract is
mistaken for a complete candidate table.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlparse

VERSION = 'published-catalogs-2-leo-publisher'
RAVEN = 'https://zenodo.org/records/19661443'
PAPERS = {'T16': 'https://arxiv.org/abs/2604.18579', 'LEO': 'https://arxiv.org/abs/2509.10619'}
ALLOWED_HOSTS = {'zenodo.org', 'cdsarc.cds.unistra.fr', 'cdsarc.u-strasbg.fr', 'archive.stsci.edu', 'content.cld.iop.org'}


def number(value):
    try:
        if getattr(value, 'mask', False):
            return None
        answer = float(value)
        return answer if math.isfinite(answer) else None
    except (ValueError, TypeError):
        return None


def parse_raven(content, table):
    from .archive import ArchiveError, tic_id
    reader = csv.DictReader(io.StringIO(content.decode('utf-8-sig')))
    if not {'ticid', 'candidate', 'bls_per', 'bls_t0', 'bls_tdur'}.issubset(reader.fieldnames or []):
        raise ArchiveError('RAVEN published table schema changed; coverage is unresolved.')
    rows = []
    for row in reader:
        fitted = number(row.get('juliet_per')) is not None
        prefix = 'juliet_' if fitted else 'bls_'
        epoch = number(row.get(prefix + 't0'))
        rows.append({'tic': tic_id(row['ticid']), 'name': f"RAVEN {row['ticid']}.{row['candidate']}",
                     'period': number(row.get(prefix + 'per')), 'epoch': epoch + 2457000 if epoch is not None else None,
                     'duration_hours': number(row.get(prefix + 'tdur')),
                     'period_error_days': max(filter(lambda v: v is not None, [number(row.get('juliet_per_uncup')), number(row.get('juliet_per_uncdn'))]), default=None),
                     'epoch_error_days': max(filter(lambda v: v is not None, [number(row.get('juliet_t0_uncup')), number(row.get('juliet_t0_uncdn'))]), default=None),
                     'ra': number(row.get('ra')), 'dec': number(row.get('dec')), 'gaia_dr3': row.get('gaia_dr3'),
                     'disposition': 'CP' if table == 'val_table.csv' else 'Published candidate',
                     'source': 'RAVEN', 'table': table, 'time_reference': 'BJD_unspecified', 'reference': 'https://doi.org/10.1093/mnras/stag512'})
    if not rows:
        raise ArchiveError('RAVEN table is empty; absence is not established.')
    return rows


def parse_manifest_csv(content, specification):
    """Normalize a reviewed publication table without guessing its time units."""
    from .archive import ArchiveError, tic_id
    fields = specification['columns']
    reader = csv.DictReader(io.StringIO(content.decode('utf-8-sig')))
    if not {'tic', 'period', 'epoch'}.issubset(fields) or not set(fields.values()).issubset(reader.fieldnames or []):
        raise ArchiveError('Published catalog columns do not match the registered schema.')
    offset = float(specification['epoch_offset_bjd'])
    if not math.isfinite(offset) or specification.get('time_system') != 'BJD_TDB':
        raise ArchiveError('Published catalog must explicitly specify BJD_TDB and its epoch offset.')
    rows = []
    for record in reader:
        row = {key: record[value] for key, value in fields.items()}
        for key in ('period', 'epoch', 'period_error_days', 'epoch_error_days', 'duration_hours', 'ra', 'dec'):
            if key in row:
                row[key] = number(row[key])
        row['tic'] = tic_id(row['tic'])
        if row.get('epoch') is not None:
            row['epoch'] += offset
        row.update(source=specification['source'], reference=specification['reference'],
                   disposition=specification.get('disposition', 'Published candidate'))
        row.setdefault('name', f"{specification['source']} TIC {row['tic']}")
        rows.append(row)
    if not rows:
        raise ArchiveError('Published candidate table is empty.')
    return rows


def _registered():
    path = os.environ.get('DISCOVERY_NOVELTY_MANIFEST')
    if not path:
        return []
    value = json.loads(Path(path).read_text())
    if value.get('schema') != 1 or not isinstance(value.get('catalogs'), list):
        raise ValueError('Unsupported published catalog manifest schema.')
    return value['catalogs']


def _download_published_catalogs():
    from .archive import ArchiveError, catalog_snapshot, request_bytes, root
    signals, checks = [], []
    for table in ('nsfp09_table.csv', 'val_table.csv', 'vet_table.csv', 'val_rp8_table.csv'):
        url = f'{RAVEN}/files/{table}?download=1'
        def load(table=table, url=url):
            content = request_bytes(url, max_bytes=8 * 1024**2, timeout=45)
            digest = hashlib.sha256(content).hexdigest()
            raw = root() / 'artifacts' / 'catalog-raw' / digest
            raw.parent.mkdir(parents=True, exist_ok=True)
            if not raw.exists():
                raw.write_bytes(content)
                from .ledger import sync_files
                sync_files(raw.parent)
            return {'rows': parse_raven(content, table), 'sha256': digest, 'raw_file': str(raw), 'url': url,
                    'scope': 'Author-deposited RAVEN 2026 table, version 1, sectors 1–55', 'version': '19661443-v1'}
        data = catalog_snapshot('published-raven-v1-' + table, load)
        signals.extend(data.get('rows', []))
        checks.append({'source': 'RAVEN', 'table': table, **{k: v for k, v in data.items() if k != 'rows'}})
    additional, additional_checks = _additional_published_catalogs()
    signals.extend(additional)
    checks.extend(additional_checks)
    registered = []
    try:
        registered = _registered()
    except (OSError, ValueError, TypeError) as exc:
        checks.append({'source': 'Published catalog manifest', 'status': 'unavailable', 'error': str(exc)})
    for spec in registered:
        source = str(spec.get('source', 'Unnamed publication'))
        def load(spec=spec):
            url = str(spec['url'])
            if urlparse(url).scheme != 'https' or urlparse(url).hostname not in ALLOWED_HOSTS:
                raise ArchiveError('Published catalog must use an allowed scientific archive origin.')
            if not spec.get('reference') or len(spec.get('sha256', '')) != 64:
                raise ArchiveError('Published table registration requires its reference and expected SHA-256.')
            content = request_bytes(url, max_bytes=24 * 1024**2, timeout=45)
            if hashlib.sha256(content).hexdigest() != spec['sha256']:
                raise ArchiveError('Published catalog changed: review and register the new hash before using it.')
            raw = root() / 'artifacts' / 'catalog-raw' / spec['sha256']
            raw.parent.mkdir(parents=True, exist_ok=True)
            if not raw.exists():
                raw.write_bytes(content)
                from .ledger import sync_files
                sync_files(raw.parent)
            return {'rows': parse_manifest_csv(content, spec), 'url': url, 'sha256': spec['sha256'],
                    'raw_file': str(raw), 'version': spec.get('version'), 'scope': spec.get('scope'), 'reference': spec['reference']}
        data = catalog_snapshot('published-' + source + '-' + str(spec.get('sha256')), load)
        signals.extend(data.get('rows', []))
        checks.append({'source': source, **{k: v for k, v in data.items() if k != 'rows'}})
    for source, paper in PAPERS.items():
        if not any(c['source'] == source for c in checks):
            checks.append({'source': source, 'status': 'unavailable', 'url': paper,
                           'reason': 'A verified machine-readable release is not registered; CTOI overlap is not complete catalog coverage.'})
    # Prefer fitted/validated records but retain table provenance in checks.
    unique = {}
    for signal in signals:
        key = (signal['source'], signal['tic'], signal['name'])
        previous = unique.get(key)
        if previous is None or signal.get('disposition') == 'CP' or (previous.get('period_error_days') is None and signal.get('period_error_days') is not None):
            unique[key] = signal
    return list(unique.values()), checks


def _manifest_token():
    path = os.environ.get('DISCOVERY_NOVELTY_MANIFEST')
    if not path:
        return VERSION
    try:
        return VERSION + ':' + hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return VERSION + ':unreadable:' + path


def _indexed_catalogs(tic=None):
    """Cache-only SQLite index: each ordinary host reads just its own rows.

    Rebuilds are atomic and serialized across worker processes. Publication
    bytes and snapshot hashes remain the scientific evidence; the index is
    disposable and contains no independent scientific decisions.
    """
    from .archive import root, retry_requested
    from .network import file_lock
    cache = root() / 'artifacts' / 'catalog-index'
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / 'published-candidates-v1.sqlite3'
    with file_lock('published-candidate-index-v1'):
        connection = sqlite3.connect(path, timeout=60)
        rebuilt = False
        try:
            connection.execute('PRAGMA journal_mode=WAL')
            connection.execute('CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            connection.execute('CREATE TABLE IF NOT EXISTS signals (tic TEXT NOT NULL, source TEXT NOT NULL, name TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(tic,source,name))')
            saved = dict(connection.execute('SELECT key,value FROM metadata'))
            token = _manifest_token()
            incomplete = any(c.get('status') != 'checked' for c in json.loads(saved.get('checks', '[]')))
            attempted_at = float(saved.get('attempted_at', float(saved.get('refresh_at', '3600')) - 3600))
            forced = incomplete and retry_requested(attempted_at)
            if saved.get('manifest') != token or float(saved.get('refresh_at', '0')) <= time.time() or forced:
                rows, checks = _download_published_catalogs()
                connection.execute('BEGIN IMMEDIATE')
                connection.execute('DELETE FROM signals')
                connection.executemany('INSERT OR REPLACE INTO signals VALUES (?,?,?,?)',
                    [(row['tic'], row['source'], row['name'], json.dumps(row, sort_keys=True, allow_nan=False)) for row in rows])
                refresh = time.time() + (21600 if all(c.get('status') == 'checked' for c in checks) else 3600)
                values = {'manifest': token, 'refresh_at': str(refresh), 'attempted_at': str(time.time()),
                          'checks': json.dumps(checks, sort_keys=True, allow_nan=False)}
                connection.executemany('INSERT OR REPLACE INTO metadata VALUES (?,?)', values.items())
                connection.commit()
                rebuilt = True
                saved = values
            query = 'SELECT payload FROM signals' + (' WHERE tic=?' if tic is not None else '') + ' ORDER BY tic,source,name'
            selected = connection.execute(query, (str(tic),) if tic is not None else ())
            return [json.loads(row[0]) for row in selected], json.loads(saved['checks'])
        finally:
            connection.close()
            if rebuilt:
                from .ledger import sync_files
                sync_files(cache)


def published_catalogs():
    return _indexed_catalogs()


def published_signals(tic):
    return _indexed_catalogs(str(tic))


def assess_novelty(candidate, known):
    matches = candidate.get('matches', [])
    established = [m for m in matches if m.get('match_confidence') in {'ephemeris', 'ephemeris_candidate', 'ambiguous_harmonic', 'single_event_association'}]
    incomplete = [c.get('source') for c in known.get('checks', []) if c.get('status') != 'checked']
    return {'policy': VERSION, 'status': 'previously_reported_or_associated' if established else 'unresolved' if incomplete else 'no_match_in_checked_catalogs',
            'matches': established, 'incomplete_sources': incomplete,
            'interpretation': 'Catalog absence is not proof of a new planet. Literature, source verification and scientific validation remain separate endpoints.'}


def parse_t16(content, *, single=False):
    """Publisher MRT schema; epoch is BJD-2457000, duration qtran*P or days."""
    from astropy.io import ascii
    from .archive import ArchiveError, tic_id
    table = ascii.read(content.decode('utf-8').splitlines(), format='cds')
    required = {'TICID', 'GAIAID', 'Sector', 'Tc', 'Duration' if single else 'P'}
    if not required.issubset(table.colnames):
        raise ArchiveError('T16 publisher table schema changed.')
    rows = []
    for r in table:
        p = None if single else number(r['P'])
        epoch = number(r['Tc'])
        row = {'source': 'T16', 'tic': tic_id(r['TICID']), 'name': f"T16 {r['TICID']} {r['Tc'] if single else r['P']}",
               'period': p, 'epoch': epoch + 2457000 if epoch is not None else None,
               'duration_hours': number(r['Duration']) * 24 if single else number(r['qtran']) * p * 24,
               'gaia_dr3': str(r['GAIAID']), 'sector': int(r['Sector']), 'single_event': single,
               'disposition': 'Published single transit' if single else 'Published candidate',
               'time_reference': 'BJD_unspecified', 'reference': 'https://doi.org/10.3847/1538-4365/ae5b6c'}
        if not single:
            row.update(period_error_days=max(abs(number(r[k])) for k in ('e_P', 'E_P')),
                       epoch_error_days=max(abs(number(r[k])) for k in ('e_Tc', 'E_Tc')),
                       ra=number(r['RAdeg']), dec=number(r['DEdeg']))
        rows.append(row)
    if len(rows) < (400 if single else 11000):
        raise ArchiveError('T16 table is truncated or unexpectedly incomplete.')
    return rows


def parse_leo(transits, dispositions, readme):
    """CDS J/AJ/170/280 byte definitions, checked before parsing fixed columns."""
    from .archive import ArchiveError, tic_id
    if b'172 TESS planet candidates' not in readme or b'BJD-2457000' not in readme:
        raise ArchiveError('LEO published table documentation changed.')
    labels = {tic_id(line[:9].strip()): line[31:45].strip() for line in dispositions.decode().splitlines() if line.strip()}
    rows = []
    for line in transits.decode().splitlines():
        if not line.strip():
            continue
        if len(line) < 208:
            raise ArchiveError('LEO published transit table has a truncated row.')
        tic = tic_id(line[:9].strip())
        rows.append({'source': 'LEO', 'tic': tic, 'name': f'LEO TIC {tic}', 'period': number(line[31:42]),
                     'period_error_days': max(abs(number(line[43:51])), abs(number(line[52:60]))),
                     'epoch': number(line[61:71]) + 2457000,
                     'epoch_error_days': max(abs(number(line[72:79])), abs(number(line[80:87]))),
                     'disposition': labels.get(tic, 'Published candidate'), 'time_reference': 'BJD_unspecified',
                     'reference': 'https://doi.org/10.3847/1538-3881/ae070a'})
    if len(rows) != 172 or len(labels) != 172:
        raise ArchiveError('LEO table size differs from the documented 172 candidates.')
    return rows


def parse_leo_publisher(transits, dispositions):
    """Join the journal's original MRT tables 2 and 4, preserving dispositions.

    The publisher and CDS use different table numbers. Neither a missing label
    nor a truncated table is evidence for an unreported candidate. The paper
    labels T0 as BJD-2457000 without a time standard: retain that uncertainty.
    """
    from astropy.io import ascii
    from .archive import ArchiveError, tic_id
    tables = [ascii.read(content.decode('utf-8').splitlines(), format='cds')
              for content in (transits, dispositions)]
    timing, labels = tables
    required = {'TIC', 'Per', 'e_Per', 'E_Per', 'T0', 'e_T0', 'E_T0'}
    if (not required.issubset(timing.colnames) or not {'TIC', 'Comment'}.issubset(labels.colnames)
            or any(len(table) != 172 or len(set(table['TIC'])) != 172 for table in tables)
            or set(timing['TIC']) != set(labels['TIC'])):
        raise ArchiveError('LEO publisher table schema, size or candidate identities changed.')
    by_tic = {tic_id(row['TIC']): str(row['Comment']).strip() for row in labels}
    rows = []
    for row in timing:
        values = {key: number(row[key]) for key in required - {'TIC'}}
        if (any(v is None for v in values.values()) or values['Per'] <= 0
                or any(values[key] < 0 for key in ('e_Per', 'E_Per', 'e_T0', 'E_T0'))):
            raise ArchiveError('LEO publisher table has invalid transit timing or uncertainty.')
        tic = tic_id(row['TIC'])
        rows.append({'source': 'LEO', 'tic': tic, 'name': f'LEO TIC {tic}',
                     'period': values['Per'], 'period_error_days': max(values['e_Per'], values['E_Per']),
                     'epoch': values['T0'] + 2457000,
                     'epoch_error_days': max(values['e_T0'], values['E_T0']),
                     'disposition': by_tic[tic], 'time_reference': 'BJD_unspecified',
                     'reference': 'https://doi.org/10.3847/1538-3881/ae070a'})
    return rows


def load_leo_publication(retain):
    """Use the journal release first; retain the independent CDS transport."""
    from .archive import ArchiveError, request_bytes
    base = 'https://content.cld.iop.org/journals/1538-3881/170/5/280/revision1/'
    try:
        files = {name: request_bytes(base + name, max_bytes=2 * 1024**2, timeout=20)
                 for name in ('ajae070at2_mrt.txt', 'ajae070at4_mrt.txt')}
        rows = parse_leo_publisher(*files.values())
        return {'rows': rows, 'file_sha256': {name: retain(content) for name, content in files.items()},
                'url': base, 'scope': '172 uniformly vetted M-dwarf candidates, sectors 1–70; publication dispositions retained',
                'reference': 'https://doi.org/10.3847/1538-3881/ae070a', 'version': 'publisher-revision1'}
    except (ArchiveError, UnicodeError, ValueError, KeyError, TypeError) as exc:
        publisher_error = str(exc)
    base = 'https://cdsarc.cds.unistra.fr/ftp/J/AJ/170/280/'
    files = {name: request_bytes(base + name, max_bytes=2 * 1024**2, timeout=20)
             for name in ('ReadMe', 'table3.dat', 'table4.dat')}
    return {'rows': parse_leo(files['table3.dat'], files['table4.dat'], files['ReadMe']),
            'file_sha256': {name: retain(content) for name, content in files.items()}, 'url': base,
            'scope': '172 uniformly vetted M-dwarf candidates, sectors 1–70; publication dispositions retained',
            'reference': 'https://doi.org/10.3847/1538-3881/ae070a', 'version': 'CDS-2026-08-07',
            'publisher_error': publisher_error}


def _additional_published_catalogs():
    from .archive import catalog_snapshot, request_bytes, root
    def retain(content):
        digest = hashlib.sha256(content).hexdigest()
        path = root() / 'artifacts' / 'catalog-raw' / digest
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(content)
            from .ledger import sync_files
            sync_files(path.parent)
        return digest
    signals, checks = [], []
    for single, filename in ((False, 'apjsae5b6ct1_mrt.txt'), (True, 'apjsae5b6ct2_mrt.txt')):
        url = 'https://content.cld.iop.org/journals/0067-0049/284/1/19/revision1/' + filename
        def load(single=single, url=url):
            content = request_bytes(url, max_bytes=8 * 1024**2, timeout=45)
            return {'rows': parse_t16(content, single=single), 'sha256': retain(content), 'url': url,
                    'scope': 'T16 Cycle 1 published single-transit table' if single else 'T16 Cycle 1 published periodic candidates',
                    'reference': 'https://doi.org/10.3847/1538-4365/ae5b6c', 'version': 'publisher-revision1'}
        data = catalog_snapshot('published-t16-v1-' + filename, load)
        signals.extend(data.get('rows', []))
        checks.append({'source': 'T16', 'table': filename, **{k:v for k,v in data.items() if k != 'rows'}})
    data = catalog_snapshot('published-leo-v2', lambda: load_leo_publication(retain))
    signals.extend(data.get('rows', []))
    checks.append({'source': 'LEO', **{k:v for k,v in data.items() if k != 'rows'}})
    return signals, checks
