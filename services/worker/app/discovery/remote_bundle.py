"""Versioned, bounded data-only transport for searches executed by paired helpers."""
from __future__ import annotations

import hashlib
from collections import OrderedDict
from importlib.metadata import version
import json
from pathlib import Path
import re
import shutil
import stat
from threading import Lock
import zipfile

from . import ledger
from .archive import atomic_json, root
from .limits import JOB_BYTES

PACKAGES = ('astropy', 'lightkurve', 'leo-vetter', 'matplotlib', 'batman-package', 'numpy', 'scipy', 'lmfit', 'celerite2')
MAX_FILES = 512
SHA = r'[a-f0-9]{64}'
_catalog_validation = OrderedDict()
_catalog_validation_lock = Lock()


def catalog_references(value):
    """Validate and collect dependencies; their presence is checked per bundle."""
    references = set()
    def visit(item):
        if isinstance(item, list):
            for child in item: visit(child)
        elif isinstance(item, dict):
            checksum = item.get('snapshot_sha256')
            if checksum is not None:
                if not isinstance(checksum, str) or not re.fullmatch(SHA, checksum):
                    raise ValueError('Invalid catalog evidence reference.')
                references.add(checksum)
            for child in item.values(): visit(child)
    visit(value)
    return frozenset(references)


def validated_catalog_references(path, byte_checksum):
    """Reuse semantic checks only after the caller hashes these exact bytes.

    The key includes both the verified byte hash and claimed canonical identity.
    No stat/mtime trust and no retained parsed catalogs. Dependencies are returned
    even on cache hits so another bundle cannot omit required evidence.
    """
    key = (path.stem, byte_checksum)
    with _catalog_validation_lock:
        if key in _catalog_validation:
            _catalog_validation.move_to_end(key)
            return _catalog_validation[key]
    data = read_json(path)
    canonical = json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    if hashlib.sha256(canonical).hexdigest() != path.stem:
        raise ValueError('Catalog snapshot checksum mismatch.')
    references = catalog_references(data)
    if len(references) > MAX_FILES:
        raise ValueError('Too many required catalog evidence files.')
    with _catalog_validation_lock:
        _catalog_validation[key] = references
        _catalog_validation.move_to_end(key)
        while len(_catalog_validation) > 256:
            _catalog_validation.popitem(last=False)
    return references


class MissingCatalogs(ValueError):
    """A referenced immutable artifact needs to be sent again in full."""


def catalog_destination(name):
    if re.fullmatch(rf'catalogs/normalized/{SHA}\.json', name):
        return root() / 'artifacts/catalog' / Path(name).name
    if re.fullmatch(rf'catalogs/raw/{SHA}', name):
        return root() / 'artifacts/catalog-raw' / Path(name).name
    return None


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def protocol():
    from .evidence import scientific_sources
    sources = {name: hashlib.sha256(content).hexdigest() for name, content in scientific_sources().items()}
    return {'schema': 1, 'science_version': ledger.SCIENCE_VERSION,
            'source_sha256': hashlib.sha256(json.dumps(sources, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
            'software': {name: version(name) for name in PACKAGES}}


def compatible_protocol(candidate, platform):
    """Only the documented platform-specific batman pins may differ at admission."""
    # requirements-production.txt pins 2.5.2 on Linux aarch64 because 2.5.3
    # has no wheel or source archive there; all other supported hosts use 2.5.3.
    # Poll currently reports OS, not architecture, so Linux admits both pins.
    allowed_batman = {'darwin': {'2.5.3'}, 'linux': {'2.5.2', '2.5.3'}}.get(platform, set())
    if not isinstance(candidate, dict) or not isinstance(candidate.get('software'), dict):
        return False
    batman = candidate['software'].get('batman-package')
    if not isinstance(batman, str) or batman not in allowed_batman:
        return False
    expected = protocol()
    if expected['software'].get('batman-package') not in {'2.5.2', '2.5.3'}:
        return False
    normalized = {**candidate, 'software': {**candidate['software'],
                  'batman-package': expected['software']['batman-package']}}
    try:
        # Canonical JSON retains exact scalar types as well as every other field.
        return json.dumps(normalized, sort_keys=True, allow_nan=False) == json.dumps(expected, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        return False


def allowed(name, targets):
    target = '(?:' + '|'.join(re.escape(t) for t in targets) + ')'
    return bool(re.fullmatch(
        rf'(result-{target}\.json|curve-{target}(?:-(?:baseline|enhanced))?\.(?:npz|meta\.json)|'
        rf'(?:source|search-source)-reference\.json|outcome\.json|target-errors\.json|'
        rf'catalogs/normalized/{SHA}\.json|catalogs/raw/{SHA})', name))


def export_bundle(directory, destination, assignment, *, known_catalogs=None):
    from .evidence import catalog_files, snapshot_source
    directory = Path(directory)
    results = []
    for path in sorted(directory.glob('result-*.json')):
        result = json.loads(path.read_text())
        # Record the exact executing sources even when a report failed early.
        snapshot_source(directory, result)
        atomic_json(path, result)
        results.append(result)
    files = {p.name: p for p in directory.iterdir() if p.is_file() and allowed(p.name, assignment['job']['targets'])}
    files.update({name: path for path, name in catalog_files(results)})
    manifest = {'schema': 1, 'job': assignment['job']['id'], 'attempt': assignment['attempt'],
                'request_key': assignment['job']['request_key'], 'protocol': assignment['protocol'],
                'files': {name: {'sha256': digest(p), 'size': p.stat().st_size} for name, p in files.items()}}
    if len(files) > MAX_FILES or sum(p.stat().st_size for p in files.values()) > JOB_BYTES:
        raise ValueError('Discovery evidence exceeds the transfer budget.')
    reused = [name for name, description in manifest['files'].items()
              if catalog_destination(name) is not None and (known_catalogs or {}).get(name) == description]
    if reused:
        manifest.update(schema=2, reused_catalogs=sorted(reused))
    with zipfile.ZipFile(destination, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('manifest.json', json.dumps(manifest, allow_nan=False))
        for name, path in files.items():
            if path.is_symlink():
                raise ValueError('Linked discovery evidence cannot be transferred.')
            if name in reused:
                continue
            archive.write(path, name)
    return digest(destination)


def read_json(path):
    def invalid(value):
        raise ValueError('Nonfinite JSON evidence.')
    return json.loads(Path(path).read_text(), parse_constant=invalid)


def validate(archive_path, staging, job, attempt):
    """No executable files, pickle arrays, archive paths, or client job state are trusted."""
    staging = Path(staging)
    required_catalogs = set()
    with zipfile.ZipFile(archive_path) as archive:
        members = archive.infolist()
        names = [p.filename for p in members]
        if len(names) != len(set(names)) or len(names) > MAX_FILES + 1 or 'manifest.json' not in names:
            raise ValueError('Invalid discovery package members.')
        if archive.getinfo('manifest.json').file_size > 128 * 1024:
            raise ValueError('Discovery manifest is too large.')
        manifest = json.loads(archive.read('manifest.json'))
        expected = job['remote_execution']
        if (manifest.get('schema') not in (1, 2) or manifest.get('job') != job['id'] or manifest.get('attempt') != attempt
                or manifest.get('request_key') != job['request_key'] or manifest.get('protocol') != expected['protocol']):
            raise ValueError('Discovery package belongs to another search or software version.')
        files = manifest.get('files', {})
        reused = manifest.get('reused_catalogs', [])
        if (not isinstance(reused, list) or any(not isinstance(name, str) for name in reused)
                or len(reused) != len(set(reused)) or (reused and manifest.get('schema') != 2)):
            raise ValueError('Invalid reused catalog references.')
        reused = set(reused)
        if (not isinstance(files, dict) or len(files) > MAX_FILES or not reused.issubset(files)
                or set(names) != {'manifest.json', *(set(files) - reused)}):
            raise ValueError('Discovery package manifest does not match its files.')
        for name, description in files.items():
            if (not allowed(name, job['targets']) or not isinstance(description, dict)
                    or type(description.get('size')) is not int or description['size'] < 0
                    or not isinstance(description.get('sha256'), str) or not re.fullmatch(SHA, description['sha256'])):
                raise ValueError('Invalid discovery evidence description.')
            if name in reused and catalog_destination(name) is None:
                raise ValueError('Only immutable catalog evidence can be reused.')
        if sum(description['size'] for description in files.values()) + archive.getinfo('manifest.json').file_size > JOB_BYTES:
            raise ValueError('Discovery evidence exceeds its expanded size budget.')
        for name, description in files.items():
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if name in reused:
                source = catalog_destination(name)
                try:
                    if not source.is_file() or source.is_symlink() or source.stat().st_size != description['size']:
                        raise MissingCatalogs('Retained catalog evidence is unavailable; resend the complete package.')
                    # Immutable catalog bytes stay available to journal replay without
                    # making another full copy for each concurrent result.
                    target.hardlink_to(source)
                except FileNotFoundError:
                    raise MissingCatalogs('Retained catalog evidence is unavailable; resend the complete package.') from None
            else:
                member = archive.getinfo(name)
                mode = member.external_attr >> 16
                if (member.is_dir() or stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG))
                        or member.flag_bits & 1):
                    raise ValueError('Unsupported discovery evidence file.')
                if description['size'] != member.file_size:
                    raise ValueError('Discovery evidence size mismatch.')
                with archive.open(member) as incoming, target.open('wb') as output:
                    shutil.copyfileobj(incoming, output, 1024 * 1024)
            checksum = digest(target)
            if checksum != description.get('sha256'):
                if name in reused:
                    raise MissingCatalogs('Retained catalog evidence is unavailable; resend the complete package.')
                raise ValueError('Discovery evidence checksum mismatch.')
            if name.startswith('catalogs/normalized/'):
                required_catalogs.update(validated_catalog_references(target, checksum))
            elif target.suffix == '.json':
                read_json(target)
            elif name.startswith('catalogs/raw/') and checksum != target.name:
                raise ValueError('Catalog source checksum mismatch.')

    outcome = read_json(staging / 'outcome.json')
    if outcome.get('state') not in {'complete', 'failed'}:
        raise ValueError('Search has no terminal outcome.')
    results = [read_json(p) for p in staging.glob('result-*.json')]
    if bool(results) != (outcome['state'] == 'complete'):
        raise ValueError('Search outcome does not match its evidence.')
    for result in results:
        tic = result.get('tic')
        if tic not in job['targets'] or not isinstance(result.get('candidates'), list):
            raise ValueError('Unexpected discovery target or missing candidate evidence.')
        if result.get('options') != {key: job[key] for key in ('period_min', 'period_max', 'trend_days', 'mask_known', 'source', 'sectors')}:
            raise ValueError('Scientific search options do not match the assignment.')
        if result.get('source_bundle', {}).get('sha256') != expected['protocol']['source_sha256']:
            raise ValueError('Scientific source provenance does not match the assignment.')
        if result.get('software') and result['software'] != expected['protocol']['software']:
            raise ValueError('Scientific package versions do not match the assignment.')
        coverage = result.get('initial_coverage', {})
        selection = coverage.get('archive_selection', {}) if isinstance(coverage, dict) else None
        if not isinstance(selection, dict):
            raise ValueError('Invalid archive lookup provenance.')
        if 'server_snapshot' in selection:
            metadata = job.get('archive_metadata', {})
            if (tic not in metadata or json.dumps(selection['server_snapshot'], sort_keys=True, allow_nan=False)
                    != json.dumps(metadata[tic], sort_keys=True, allow_nan=False)):
                raise ValueError('Archive lookup provenance does not match the assignment.')
        if not (staging / f'curve-{tic}.npz').is_file():
            raise ValueError('Missing retained cadence evidence.')
    from .cadence import read_table
    for path in staging.glob('curve-*.npz'):
        if not path.with_suffix('.meta.json').exists():
            raise ValueError('Missing cadence checksum manifest.')
        # Bound the inner NPZ expansion before NumPy allocates arrays.
        with zipfile.ZipFile(path) as arrays:
            if sum(p.file_size for p in arrays.infolist()) > JOB_BYTES or len(arrays.infolist()) != 3:
                raise ValueError('Cadence arrays exceed their memory budget.')
        read_table(path)  # allow_pickle=False, schema/dtype and checksum validation
    for path in staging.glob('*source-reference.json'):
        reference = read_json(path)
        checksum = hashlib.sha256(json.dumps(reference['files'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if reference.get('sha256') != checksum or checksum != expected['protocol']['source_sha256']:
            raise ValueError('Source reference does not match the assigned implementation.')

    required_catalogs.update(catalog_references(results))
    for checksum in required_catalogs:
        if not (staging / 'catalogs' / 'normalized' / f'{checksum}.json').is_file():
            raise ValueError('Missing retained catalog evidence.')
    return outcome


def publish_files(staging, directory):
    """Replayable publication. Scientific source comes only from the installed release."""
    from .cadence import share_identical_table
    for source in Path(staging).rglob('*'):
        if not source.is_file(): continue
        name = source.relative_to(staging)
        if name.parts[:2] == ('catalogs', 'normalized'):
            destination = root() / 'artifacts/catalog' / name.name
        elif name.parts[:2] == ('catalogs', 'raw'):
            destination = root() / 'artifacts/catalog-raw' / name.name
        else:
            destination = Path(directory) / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists() and source.samefile(destination):
            ledger.track_file(destination)
            continue
        temporary = destination.with_name('.remote-' + destination.name)
        shutil.copyfile(source, temporary)
        temporary.replace(destination)
        if destination.suffix == '.npz':
            share_identical_table(destination)
        # The journal replays a crash between replacement and this index update.
        # Never scan historical shared artifacts while holding the manager lock.
        ledger.track_file(destination)
