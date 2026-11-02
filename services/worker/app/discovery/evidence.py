"""Immutable content-addressed source bundles shared across scientific jobs."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from pathlib import PurePosixPath
import re
import shutil
import tempfile

from .archive import atomic_json, root


def scientific_sources():
    base = Path(__file__).parent
    paths = [*base.glob('*.py'), * (base / 'covariance').glob('*.py'), base / 'covariance' / 'frozen_policy.json']
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in sorted(paths)}


def snapshot_source(directory, result, folder='source'):
    if folder not in {'source', 'followup-source', 'recheck-source', 'search-source', 'render-source', 'attribution-source'}:
        raise ValueError('Unsupported source bundle role.')
    sources = scientific_sources()
    hashes = {name: hashlib.sha256(content).hexdigest() for name, content in sources.items()}
    digest = hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    store = root() / 'artifacts' / 'source'
    store.mkdir(parents=True, exist_ok=True)
    bundle = store / digest
    if not bundle.exists():
        temporary = Path(tempfile.mkdtemp(dir=store, prefix='.bundle-'))
        try:
            code = temporary / 'app' / 'discovery'
            code.mkdir(parents=True)
            (code.parent / '__init__.py').write_text('')
            for name, content in sources.items():
                target = code / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            atomic_json(temporary / 'manifest.json', {'sha256': digest, 'files': hashes})
            try:
                os.rename(temporary, bundle)
                from .ledger import sync_files
                sync_files(bundle)
            except OSError:
                if not bundle.exists():
                    raise
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
    reference = {'schema': 1, 'sha256': digest, 'files': hashes}
    atomic_json(Path(directory) / f'{folder}-reference.json', reference)
    result.update(source_bundle=reference, source_sha256=hashes)
    return reference


SOURCE_FOLDERS = ('source', 'followup-source', 'recheck-source', 'search-source', 'render-source',
                  'attribution-source', 'investigation-source')


def share_source_file(content, destination):
    """Save a snapshot file as a hard link to one content-addressed copy.

    The replacement is atomic and never writes into an inode another job shares.
    Filesystems without hard links, or at their link limit, keep a full copy.
    """
    destination = Path(destination)
    stored = root() / 'artifacts' / 'source-files' / f'{hashlib.sha256(content).hexdigest()}.py'
    if destination.exists() and stored.exists() and destination.samefile(stored):
        return
    stored.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.source-link-') as temporary:
        linked = Path(temporary) / destination.name
        try:
            if not stored.exists():
                linked.write_bytes(content)
                try:
                    os.link(linked, stored)
                except FileExistsError:
                    pass
                linked.unlink()
            os.link(stored, linked)
            # Verify the linked inode itself before it replaces good bytes.
            if linked.read_bytes() != content:
                raise ValueError('Stored source differs from its hash.')
        except (OSError, NotImplementedError, ValueError):
            linked.unlink(missing_ok=True)
            linked.write_bytes(content)
        os.replace(linked, destination)


def share_job_sources():
    """Link finished jobs' copied source snapshots to shared copies; returns files checked."""
    base, checked = root(), 0
    for record in [*(base / 'shared' / 'jobs').glob('*/job.json'), *(base / 'jobs').glob('*/*/job.json')]:
        try:
            if json.loads(record.read_text()).get('state') not in {'complete', 'failed', 'cancelled'}:
                continue
            # Listed first: linking creates temporary folders beside each file.
            paths = [path for folder in SOURCE_FOLDERS for path in (record.parent / folder).rglob('*.py')
                     if not any(part.startswith('.') for part in path.relative_to(record.parent).parts)]
            for path in paths:
                if path.is_file() and not path.is_symlink():
                    share_source_file(path.read_bytes(), path)
                    checked += 1
        except (OSError, ValueError):
            # A job deleted or rewritten mid-pass keeps whatever it has.
            continue
    return checked


def bundle_files(directory, folder='source'):
    """Expand a verified bundle for portable offline exports, including legacy jobs."""
    reference = Path(directory) / f'{folder}-reference.json'
    if not reference.exists():
        return [(p, str(p.relative_to(directory))) for p in (Path(directory) / folder).rglob('*.py')]
    saved = json.loads(reference.read_text())
    digest = saved.get('sha256', '')
    if not re.fullmatch('[a-f0-9]{64}', digest):
        raise ValueError('Invalid scientific source reference.')
    hashes = saved['files']
    expected = hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    if expected != digest:
        raise ValueError('Scientific source manifest does not match its hash.')
    code = root() / 'artifacts' / 'source' / digest / 'app' / 'discovery'
    files = [(code.parent / '__init__.py', f'{folder}/app/__init__.py')]
    for name, checksum in hashes.items():
        parts = PurePosixPath(name).parts
        if (not parts or '..' in parts or name.startswith('/') or '\\' in name
                or not (len(parts) == 1 and name.endswith('.py')
                        or len(parts) == 2 and parts[0] == 'covariance'
                        and (name.endswith('.py') or name == 'covariance/frozen_policy.json'))):
            raise ValueError('Invalid scientific source filename.')
        path = code / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            raise ValueError('Scientific source bundle failed integrity verification.')
        files.append((path, f'{folder}/app/discovery/{name}'))
    return files


def catalog_files(results):
    """Resolve only hash-addressed catalog evidence, never stored absolute paths.

    Normalized snapshots establish exactly what was searched, including a lack of
    matches. Publisher bytes additionally preserve the original table when saved.
    """
    files, seen = [], set()

    def visit(value):
        if isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            digest = value.get('snapshot_sha256')
            if digest is not None and digest not in seen:
                if not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest):
                    raise ValueError('Invalid catalog snapshot reference.')
                seen.add(digest)
                path = root() / 'artifacts' / 'catalog' / f'{digest}.json'
                payload = json.loads(path.read_text())
                canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
                if hashlib.sha256(canonical).hexdigest() != digest:
                    raise ValueError('Catalog snapshot failed integrity verification.')
                files.append((path, f'catalogs/normalized/{digest}.json'))
                visit(payload)
            raw_hashes = [value.get('sha256')]
            if isinstance(value.get('file_sha256'), dict):
                raw_hashes.extend(value['file_sha256'].values())
            for raw_hash in raw_hashes:
                if not isinstance(raw_hash, str) or not re.fullmatch('[a-f0-9]{64}', raw_hash):
                    continue
                path = root() / 'artifacts' / 'catalog-raw' / raw_hash
                name = f'catalogs/raw/{raw_hash}'
                if name in seen or not path.exists():
                    continue
                if hashlib.sha256(path.read_bytes()).hexdigest() != raw_hash:
                    raise ValueError('Raw catalog evidence failed integrity verification.')
                files.append((path, name))
                seen.add(name)
            for item in value.values():
                visit(item)

    visit(results)
    return files
