"""Bounded, reproducible Moons input cache with transactional reservations.

Only this module's content-addressed files can be removed. The survey ledger,
results, observation originals and other surveys are never eviction candidates.
Downloads happen outside database transactions; a fencing token prevents an
expired downloader from publishing over its replacement.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
from uuid import uuid4

from .store import CapacityError, Conflict, key, uuid

DOWNLOAD_SECONDS = 180
TRANSFER_SECONDS = 180


class Cache:
    def __init__(self, store, *, budget_bytes=None, free_bytes=None, ttl_seconds=86400):
        self.store = store
        self.root = store.root / 'cache'
        self.root.mkdir(exist_ok=True)
        if self.root.is_symlink():
            raise ValueError('The Moons cache must be a real directory.')
        self.budget = int(budget_bytes if budget_bytes is not None else
                          os.environ.get('EXOPLANET_WORLD_MOONS_CACHE_BYTES', 2*1024**3))
        self.free = int(free_bytes if free_bytes is not None else
                        os.environ.get('EXOPLANET_WORLD_MOONS_FREE_BYTES', 1024**3))
        self.ttl = ttl_seconds
        if self.budget < 1 or self.free < 0 or not 0 <= self.ttl <= 30*86400:
            raise ValueError('Invalid Moons cache limits.')

    def path(self, identifier):
        return self.root / (key(identifier) + '.bin')

    def _temporary(self, identifier, owner):
        return self.root / f'.partial-{key(identifier)}-{uuid(owner)}'

    @staticmethod
    def _pinned(db, identifier, now):
        return bool(db.execute('''SELECT 1 FROM cache_pins WHERE key=? AND expires>?
            UNION ALL SELECT 1 FROM task_inputs i JOIN leases l ON i.task=l.task
            WHERE i.key=? AND l.expires>? LIMIT 1''', (identifier,now,identifier,now)).fetchone())

    def _unlink(self, path):
        # Paths are constructed from validated hashes/tokens, never from a result.
        if path.parent != self.root or path.is_symlink():
            raise ValueError('Refusing to remove an unexpected cache object.')
        path.unlink(missing_ok=True)

    def _remove(self, db, row):
        self._unlink(self.path(row['key']))
        if row['owner']:
            self._unlink(self._temporary(row['key'],row['owner']))
        db.execute('DELETE FROM cache_pins WHERE key=?', (row['key'],))
        db.execute('DELETE FROM cache WHERE key=?', (row['key'],))

    def _trim(self, db, *, reserve=0, exclude=None, expired_only=False):
        now = self.store.clock()
        self.store._expire(db)
        rows = db.execute('SELECT * FROM cache ORDER BY accessed,key').fetchall()
        total = sum(row['size'] for row in rows)
        available = shutil.disk_usage(self.root).free
        pending = 0
        physical = {}
        for row in rows:
            paths = [self.path(row['key'])]
            if row['owner']:
                paths.append(self._temporary(row['key'],row['owner']))
            physical[row['key']] = sum(p.stat().st_size for p in paths if p.is_file() and not p.is_symlink())
            if row['state'] == 'downloading':
                pending += max(0,row['size']-physical[row['key']])
        selected = []
        def choose(row):
            nonlocal total, available, pending
            selected.append(row)
            total -= row['size']
            available += physical[row['key']]
            if row['state'] == 'downloading':
                pending -= max(0,row['size']-physical[row['key']])
        def pressure():
            return total+reserve > self.budget or available < self.free+reserve+pending
        eligible = []
        for row in rows:
            stale_download = row['state'] == 'downloading' and row['expires'] <= now
            expired = row['state'] == 'ready' and row['accessed'] <= now-self.ttl
            if row['key'] == exclude or row['protected'] or self._pinned(db,row['key'],now):
                continue
            if row['state'] == 'downloading' and not stale_download:
                continue
            if stale_download or expired:
                choose(row)
            else:
                eligible.append(row)
        for row in eligible:
            if pressure() and not expired_only:
                choose(row)
        # Decide whether admission is possible before unlinking anything. A
        # transaction rollback must not restore metadata for evicted bytes.
        if pressure():
            raise CapacityError('Moons is waiting for cache space; active work and protected evidence are retained.')
        for row in selected:
            self._remove(db,row)
        return {'evicted_bytes':sum(row['size'] for row in selected), 'accounted_bytes':total}

    def trim(self):
        with self.store.connection(write=True) as db:
            self._sweep_orphans(db)
            return self._trim(db)

    def _sweep_orphans(self,db):
        """Recover interrupted writes only inside the private cache namespace."""
        rows=db.execute('SELECT key,owner FROM cache').fetchall()
        expected={row['key']+'.bin' for row in rows}
        expected.update(f'.partial-{row["key"]}-{row["owner"]}' for row in rows if row['owner'])
        for path in self.root.iterdir():
            if path.name in expected or path.is_symlink():continue
            if (re.fullmatch(r'[a-f0-9]{64}\.bin',path.name) or
                    re.fullmatch(r'\.partial-[a-f0-9]{64}-[a-f0-9-]{36}',path.name)):
                if path.is_file():self._unlink(path)

    def reserve(self, identifier, maximum_bytes):
        identifier = key(identifier)
        if not isinstance(maximum_bytes,int) or not 0 < maximum_bytes <= self.budget:
            raise CapacityError('This input exceeds the configured Moons cache limit.')
        now = self.store.clock()
        with self.store.connection(write=True) as db:
            self._sweep_orphans(db)
            row = db.execute('SELECT * FROM cache WHERE key=?', (identifier,)).fetchone()
            if row and row['state'] == 'ready' and self.path(identifier).is_file():
                if self.path(identifier).is_symlink():
                    raise ValueError('Unexpected symbolic link in the cache.')
                db.execute('UPDATE cache SET accessed=? WHERE key=?', (now,identifier))
                return {'state':'ready', 'key':identifier, 'bytes':row['size'], 'sha256':row['sha256']}
            if row and row['state'] == 'downloading' and row['expires'] > now:
                return {'state':'waiting', 'key':identifier, 'retry_after':2}
            if row:
                # Stale writes may still have a live consumer waiting for data.
                # Replacing the reservation is safe; its old token is fenced.
                self._remove(db,row)
            self._trim(db,reserve=maximum_bytes,exclude=identifier)
            owner = str(uuid4())
            db.execute('INSERT INTO cache(key,state,size,owner,expires,accessed) VALUES(?,?,?,?,?,?)',
                       (identifier,'downloading',maximum_bytes,owner,now+DOWNLOAD_SECONDS,now))
            return {'state':'download', 'key':identifier, 'owner':owner, 'maximum_bytes':maximum_bytes}

    def _reservation(self, db, identifier, owner):
        row = db.execute("SELECT * FROM cache WHERE key=? AND owner=? AND state='downloading' AND expires>?",
                         (key(identifier),uuid(owner),self.store.clock())).fetchone()
        if not row:
            raise Conflict('This input download reservation expired.')
        return row

    def renew(self, reservation):
        with self.store.connection(write=True) as db:
            self._reservation(db,reservation['key'],reservation['owner'])
            db.execute('UPDATE cache SET expires=? WHERE key=?',
                       (self.store.clock()+DOWNLOAD_SECONDS,reservation['key']))

    def abandon(self, reservation):
        identifier, owner = key(reservation['key']), uuid(reservation['owner'])
        with self.store.connection(write=True) as db:
            row = db.execute("SELECT * FROM cache WHERE key=? AND owner=? AND state='downloading'", (identifier,owner)).fetchone()
            if row:
                self._remove(db,row)
            else:
                self._unlink(self._temporary(identifier,owner))

    def install(self, reservation, chunks, *, expected_sha256=None):
        """Consume bounded chunks. Never buffer the whole archive product in RAM."""
        identifier, owner = key(reservation['key']), uuid(reservation['owner'])
        expected_sha256 = key(expected_sha256) if expected_sha256 else None
        temporary = self._temporary(identifier,owner)
        size, digest = 0, hashlib.sha256()
        self.renew(reservation)
        checked = self.store.clock()
        try:
            # A reservation is single-use. O_EXCL also refuses pre-existing links.
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor,'wb') as output:
                for chunk in chunks:
                    if not isinstance(chunk, (bytes,bytearray,memoryview)):
                        raise ValueError('A download yielded non-binary data.')
                    size += len(chunk)
                    if size > reservation['maximum_bytes']:
                        raise CapacityError('This input exceeds its reserved download size.')
                    if self.store.clock()-checked >= 20:
                        self.renew(reservation)
                        checked = self.store.clock()
                    if shutil.disk_usage(self.root).free < self.free+len(chunk):
                        raise CapacityError('Moons is waiting for free disk space.')
                    output.write(chunk)
                    digest.update(chunk)
                output.flush()
                os.fsync(output.fileno())
            checksum = digest.hexdigest()
            if not size or expected_sha256 and checksum != expected_sha256:
                raise ValueError('The input failed its size or integrity check.')
            with self.store.connection(write=True) as db:
                self._reservation(db,identifier,owner)
                # A crash after rename leaves a reserved entry: recovery removes
                # it and re-downloads, without accepting unrecorded bytes.
                os.replace(temporary,self.path(identifier))
                db.execute("UPDATE cache SET state='ready',size=?,sha256=?,owner=NULL,expires=0,accessed=? WHERE key=?",
                           (size,checksum,self.store.clock(),identifier))
            return {'state':'ready', 'key':identifier, 'bytes':size, 'sha256':checksum}
        except BaseException:
            self.abandon(reservation)
            raise

    @contextmanager
    def open(self, identifier, *, verify=True):
        """Pin an open transfer independently of the assignment's compute lease."""
        identifier, token = key(identifier), str(uuid4())
        source = None
        try:
            with self.store.connection(write=True) as db:
                row = db.execute("SELECT * FROM cache WHERE key=? AND state='ready'", (identifier,)).fetchone()
                if not row:
                    raise FileNotFoundError(identifier)
                source = open(self.path(identifier),'rb') if not self.path(identifier).is_symlink() else None
                if source is None or not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise ValueError('Unexpected cache object.')
                if os.fstat(source.fileno()).st_size != row['size']:
                    raise ValueError('Cached input size changed.')
                db.execute('INSERT INTO cache_pins VALUES(?,?,?)', (identifier,token,self.store.clock()+TRANSFER_SECONDS))
                db.execute('UPDATE cache SET accessed=? WHERE key=?', (self.store.clock(),identifier))
                metadata = {'key':identifier, 'sha256':row['sha256'], 'bytes':row['size']}
            if verify:
                digest = hashlib.sha256()
                for chunk in iter(lambda: source.read(256*1024),b''):
                    digest.update(chunk)
                if digest.hexdigest() != metadata['sha256']:
                    raise ValueError('Cached input checksum changed.')
                source.seek(0)
            def renew():
                with self.store.connection(write=True) as db:
                    changed = db.execute('UPDATE cache_pins SET expires=? WHERE key=? AND token=? AND expires>?',
                                         (self.store.clock()+TRANSFER_SECONDS,identifier,token,self.store.clock())).rowcount
                    if not changed:
                        raise Conflict('The input transfer expired; resume the download.')
            yield source, metadata, renew
        finally:
            if source:
                source.close()
            with self.store.connection(write=True) as db:
                db.execute('DELETE FROM cache_pins WHERE key=? AND token=?', (identifier,token))

    def protect(self, identifier, protected=True):
        """Scientific promotion protects inputs; full storage then pauses admission."""
        with self.store.connection(write=True) as db:
            changed = db.execute('UPDATE cache SET protected=? WHERE key=?', (int(protected),key(identifier))).rowcount
            if not changed:
                raise FileNotFoundError(identifier)

    def summary(self):
        with self.store.connection() as db:
            rows = db.execute('SELECT state,COALESCE(SUM(size),0) FROM cache GROUP BY state').fetchall()
            protected = db.execute('SELECT COALESCE(SUM(size),0) FROM cache WHERE protected=1').fetchone()[0]
        values = dict(rows)
        return {'limit_bytes':self.budget, 'stored_bytes':values.get('ready',0),
                'reserved_bytes':values.get('downloading',0), 'protected_bytes':protected,
                'expires_after_seconds':self.ttl}
