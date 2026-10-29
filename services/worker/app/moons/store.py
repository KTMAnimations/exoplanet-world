"""Transactional work allocation for Moons, isolated from observation storage.

SQLite WAL is the durable task/result ledger (not a disposable cache). Every
publication, receipt and contributor credit is one transaction. Network and
scientific computation must happen outside these transactions.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
from uuid import UUID, uuid4
from .encoding import canonical as scientific_json
from .selection import POLICY as SELECTION_POLICY

LEASE_SECONDS = 180
CHECKPOINT_BYTES = 512 * 1024
RESULT_BYTES = 2 * 1024**2
_KEY = re.compile(r'^[a-f0-9]{64}$')
# Use the same generation/science scope for counters, lists and result history.
_RESULT_SCOPE = '''FROM results r JOIN tasks t ON t.id=r.task
    LEFT JOIN meta g ON g.key='run-generation:'||t.target
    LEFT JOIN meta s ON s.key='active-science' '''
_CURRENT_RESULT = '''(COALESCE(json_extract(t.specification,'$.configuration.generation'),'initial')
    =COALESCE(json_extract(g.payload,'$'),'initial')
    AND json_extract(t.specification,'$.science')
    =COALESCE(json_extract(s.payload,'$'),json_extract(t.specification,'$.science')))'''
_ELIGIBLE_TARGET = f'''(json_extract(p.payload,'$.eligibility.state')='eligible'
    AND json_extract(p.payload,'$.eligibility.policy')='{SELECTION_POLICY}'
    AND json_extract(p.payload,'$.eligibility.parameter_sha256')=json_extract(p.payload,'$.parameter_sha256')
    AND json_extract(p.payload,'$.eligibility.generation')=COALESCE(
      (SELECT json_extract(generation.payload,'$') FROM meta generation WHERE generation.key='run-generation:'||p.id),'initial')
    AND json_extract(p.payload,'$.eligibility.science')=COALESCE(
      (SELECT json_extract(active.payload,'$') FROM meta active WHERE active.key='active-science'),json_extract(p.payload,'$.eligibility.science')))'''


class Conflict(ValueError):
    """An expired/obsolete executor cannot mutate the current task."""


class CapacityError(ValueError):
    """A bounded resource is full; retry without discarding durable work."""


def canonical(value, limit=None):
    encoded = scientific_json(value)
    if limit is not None and len(encoded.encode()) > limit:
        raise ValueError('This record exceeds its storage limit.')
    return encoded


def identity(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def key(value):
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise ValueError('Invalid content identity.')
    return value


def uuid(value):
    return str(UUID(str(value)))


def root():
    return Path(os.environ.get('EXOPLANET_WORLD_WORK_ROOT',
                os.environ.get('EXORELAY_WORK_ROOT', '/work'))) / 'moons'


class Store:
    def __init__(self, directory=None, *, clock=time.time):
        self.root = Path(directory) if directory is not None else root()
        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink():
            raise ValueError('Moons storage must be a real directory.')
        self.path = self.root / 'survey.sqlite3'
        self.clock = clock
        with self.connection() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS targets (
                  id TEXT PRIMARY KEY, name TEXT NOT NULL, host TEXT NOT NULL,
                  payload TEXT NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS targets_name ON targets(name COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS targets_host ON targets(host);
                CREATE TABLE IF NOT EXISTS tasks (
                  id TEXT PRIMARY KEY, target TEXT NOT NULL, stage TEXT NOT NULL,
                  specification TEXT NOT NULL, capability TEXT NOT NULL,
                  memory_bytes INTEGER NOT NULL, input_bytes INTEGER NOT NULL,
                  priority REAL NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
                  created REAL NOT NULL, updated REAL NOT NULL,
                  not_before REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
                  exclude_peer TEXT, error TEXT);
                CREATE INDEX IF NOT EXISTS tasks_queue ON tasks(state,capability,not_before,priority,created);
                CREATE INDEX IF NOT EXISTS tasks_target ON tasks(target,created);
                CREATE TABLE IF NOT EXISTS dependencies (
                  task TEXT NOT NULL REFERENCES tasks(id),
                  parent TEXT NOT NULL REFERENCES tasks(id), PRIMARY KEY(task,parent));
                CREATE TABLE IF NOT EXISTS peers (
                  id TEXT PRIMARY KEY, instance TEXT NOT NULL, sequence INTEGER NOT NULL,
                  active INTEGER NOT NULL, seen REAL NOT NULL,
                  capabilities TEXT NOT NULL, memory_bytes INTEGER NOT NULL,
                  input_bytes INTEGER NOT NULL, slots INTEGER NOT NULL,
                  submitted INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS leases (
                  task TEXT PRIMARY KEY REFERENCES tasks(id),
                  peer TEXT NOT NULL REFERENCES peers(id), instance TEXT NOT NULL,
                  attempt TEXT UNIQUE NOT NULL, expires REAL NOT NULL,
                  progress REAL NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS leases_peer ON leases(peer,instance);
                CREATE TABLE IF NOT EXISTS checkpoints (
                  task TEXT PRIMARY KEY REFERENCES tasks(id),
                  revision INTEGER NOT NULL, payload TEXT NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS results (
                  task TEXT PRIMARY KEY REFERENCES tasks(id),
                  peer TEXT NOT NULL, instance TEXT NOT NULL, attempt TEXT UNIQUE NOT NULL,
                  digest TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS results_peer_created ON results(peer,created DESC);
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS cache (
                  key TEXT PRIMARY KEY, state TEXT NOT NULL, size INTEGER NOT NULL,
                  sha256 TEXT, owner TEXT, expires REAL NOT NULL DEFAULT 0,
                  accessed REAL NOT NULL, protected INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS cache_pins (
                  key TEXT NOT NULL REFERENCES cache(key), token TEXT NOT NULL,
                  expires REAL NOT NULL, PRIMARY KEY(key,token));
                CREATE INDEX IF NOT EXISTS cache_pin_expiry ON cache_pins(expires);
                CREATE TABLE IF NOT EXISTS task_inputs (
                  task TEXT NOT NULL REFERENCES tasks(id),
                  key TEXT NOT NULL, PRIMARY KEY(task,key));
            ''')

    @contextmanager
    def connection(self, *, write=False):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA busy_timeout=15000')
        try:
            if write:
                db.execute('BEGIN IMMEDIATE')
            yield db
            if write:
                db.execute('COMMIT')
        except BaseException:
            if db.in_transaction:
                db.execute('ROLLBACK')
            raise
        finally:
            db.close()

    def set_meta(self, name, value):
        with self.connection(write=True) as db:
            db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (name, canonical(value, RESULT_BYTES)))

    def get_meta(self, name, default=None):
        with self.connection() as db:
            row = db.execute('SELECT payload FROM meta WHERE key=?', (name,)).fetchone()
        return json.loads(row['payload']) if row else default

    def upsert_targets(self, targets):
        values = [(key(t['id']), str(t['name']), str(t['host']), canonical(t, 256*1024), self.clock())
                  for t in targets]
        with self.connection(write=True) as db:
            for index,row in enumerate(values):
                current=db.execute("SELECT p.payload,g.payload AS generation FROM targets p LEFT JOIN meta g ON g.key='run-generation:'||p.id WHERE p.id=?",(row[0],)).fetchone()
                if current:
                    incoming=json.loads(row[3]);old=json.loads(current['payload'])
                    generation=json.loads(current['generation']) if current['generation'] else 'initial'
                    if incoming.get('assessment',{}).get('generation','initial')!=generation:
                        incoming['assessment']=old.get('assessment',{})
                        incoming.pop('eligibility',None)
                        if old.get('eligibility'):incoming['eligibility']=old['eligibility']
                        values[index]=(*row[:3],canonical(incoming,256*1024),row[4])
            db.executemany('INSERT OR REPLACE INTO targets VALUES(?,?,?,?,?)', values)
            db.executemany("INSERT OR IGNORE INTO meta SELECT ?,payload FROM meta WHERE key='survey-generation'",
                           [('run-generation:'+row[0],) for row in values])

    def targets(self, *, search='', offset=0, limit=50, view='all', qualified_only=False):
        if not 0 <= offset or not 1 <= limit <= 100:
            raise ValueError('Invalid catalogue page.')
        pattern = '%' + search[:100].replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
        filters={'all':'1=1','signals':"json_extract(payload,'$.assessment.score')>=10",
                 'searched':"json_extract(payload,'$.assessment.current_result_task') IS NOT NULL",
                 'pending':"COALESCE(json_extract(payload,'$.assessment.state'),'not-searched') IN ('not-searched','measuring','joint-search')",
                 'needs-data':"json_extract(payload,'$.assessment.state') IN ('data-needed','data-unusable','physical-priors-needed','insufficient-transits','larger-allocation-needed')"}
        if view not in filters:raise ValueError('Unknown catalogue view.')
        where="name LIKE ? ESCAPE '\\' AND ("+filters[view]+')'
        if qualified_only:where+=' AND '+_ELIGIBLE_TARGET
        with self.connection() as db:
            total = db.execute('SELECT COUNT(*) FROM targets p WHERE '+where, (pattern,)).fetchone()[0]
            rows = db.execute('SELECT payload FROM targets p WHERE '+where+' ORDER BY name COLLATE NOCASE LIMIT ? OFFSET ?',
                              (pattern, limit, offset)).fetchall()
        return {'total': total, 'targets': [json.loads(row['payload']) for row in rows]}

    def target(self, identifier, *, with_generation=False):
        with self.connection() as db:
            row = db.execute("SELECT p.payload,g.payload AS generation FROM targets p LEFT JOIN meta g ON g.key='run-generation:'||p.id WHERE p.id=?", (key(identifier),)).fetchone()
        if not row:
            raise KeyError(identifier)
        value=json.loads(row['payload'])
        return (value,json.loads(row['generation']) if row['generation'] else 'initial') if with_generation else value

    def patch_target(self, identifier, **fields):
        if any(name not in ('coverage','assessment','eligibility') for name in fields):
            raise ValueError('Only survey coverage and assessment may be patched.')
        with self.connection(write=True) as db:
            row=db.execute('SELECT payload FROM targets WHERE id=?',(key(identifier),)).fetchone()
            if not row:raise KeyError(identifier)
            assessment=fields.get('assessment',fields.get('eligibility',{}))
            if 'generation' in assessment:
                generation=db.execute('SELECT payload FROM meta WHERE key=?',('run-generation:'+identifier,)).fetchone()
                if assessment['generation']!=(json.loads(generation['payload']) if generation else 'initial'):
                    raise Conflict('This assessment belongs to a superseded generation.')
            value={**json.loads(row['payload']),**fields}
            db.execute('UPDATE targets SET payload=?,updated=? WHERE id=?',
                       (canonical(value,256*1024),self.clock(),identifier))
        return value

    def task(self, identifier):
        with self.connection() as db:
            row=db.execute('SELECT * FROM tasks WHERE id=?',(key(identifier),)).fetchone()
        if not row:raise KeyError(identifier)
        return {**dict(row),'specification':json.loads(row['specification'])}

    def target_tasks(self, identifier):
        with self.connection() as db:
            rows=db.execute('''SELECT t.id,t.stage,t.state,t.specification,t.attempts,t.error,t.updated,
                r.peer,r.digest FROM tasks t LEFT JOIN results r ON t.id=r.task
                WHERE t.target=? ORDER BY t.created,t.id''',(key(identifier),)).fetchall()
        return [{**dict(row),'specification':json.loads(row['specification'])} for row in rows]

    def companions(self, identifier):
        target=self.target(identifier)
        with self.connection() as db:
            rows=db.execute('SELECT payload FROM targets WHERE host=?',(target['host'],)).fetchall()
        return [json.loads(row['payload']) for row in rows]

    def authorize(self, task,peer,instance,attempt):
        with self.connection() as db:
            self._owns(db,task,peer,instance,attempt)

    def peer_summary(self,peer):
        with self.connection() as db:
            row=db.execute('SELECT submitted,active,seen,instance FROM peers WHERE id=?',(uuid(peer),)).fetchone()
            current=db.execute('SELECT COUNT(*) '+_RESULT_SCOPE+' WHERE r.peer=? AND '+_CURRENT_RESULT,
                               (uuid(peer),)).fetchone()[0]
        return {**(dict(row) if row else {'submitted':0,'active':False,'seen':None,'instance':None}),
                'current_submitted':current}

    def enqueue(self, *, target, stage, science, configuration, inputs=(), depends=(),
                shard=0, capability='moons-screen-v1', memory_bytes=256*1024**2,
                input_bytes=32*1024**2, priority=0, exclude_peer=None):
        """Retries share an identity; independent scientific checks use a new shard."""
        if not 0 <= memory_bytes <= 64*1024**3 or not 0 <= input_bytes <= 1024**3:
            raise ValueError('Invalid resource requirements.')
        if not math.isfinite(priority) or not re.fullmatch(r'[a-z][a-z0-9-]{0,63}', stage):
            raise ValueError('Invalid task priority or stage.')
        if not re.fullmatch(r'[a-z][a-z0-9-]{0,63}', capability):
            raise ValueError('Invalid science capability.')
        dependencies = sorted({key(p) for p in depends})
        specification = {'target': key(target), 'stage': stage, 'science': key(science),
                         'configuration': configuration, 'inputs': sorted({key(p) for p in inputs}),
                         'dependencies': dependencies, 'shard': shard, 'capability': capability}
        encoded = canonical(specification, 256*1024)
        identifier = identity(specification)
        now = self.clock()
        with self.connection(write=True) as db:
            generation=db.execute('SELECT payload FROM meta WHERE key=?',('run-generation:'+target,)).fetchone()
            current=json.loads(generation['payload']) if generation else 'initial'
            if configuration.get('generation','initial') != current:
                raise Conflict('This analysis generation has been superseded.')
            for parent in dependencies:
                row=db.execute('SELECT specification FROM tasks WHERE id=?',(parent,)).fetchone()
                if not row or json.loads(row['specification'])['configuration'].get('generation','initial')!=current:
                    raise Conflict('A prerequisite belongs to an older analysis generation.')
            db.execute('''INSERT OR IGNORE INTO tasks
                (id,target,stage,specification,capability,memory_bytes,input_bytes,priority,created,updated,exclude_peer)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                (identifier, target, stage, encoded, capability, memory_bytes, input_bytes, priority,
                 now, now, uuid(exclude_peer) if exclude_peer else None))
            db.executemany('INSERT OR IGNORE INTO dependencies VALUES(?,?)', [(identifier,p) for p in dependencies])
            # Scheduling policy is not part of immutable scientific identity.
            db.execute("UPDATE tasks SET priority=? WHERE id=? AND state='queued'",(priority,identifier))
            db.executemany('INSERT OR IGNORE INTO task_inputs VALUES(?,?)', [(identifier,p) for p in specification['inputs']])
            db.execute("UPDATE tasks SET state='queued',updated=? WHERE id=? AND state='superseded'",(now,identifier))
        return identifier

    def generation(self, target):
        return self.get_meta('run-generation:'+key(target),'initial')

    @staticmethod
    def _reset_snapshot(db):
        tables=('targets','tasks','results','peers','leases','checkpoints','dependencies','task_inputs','cache')
        counts={table:db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0] for table in tables}
        # Membership and revisions matter, not just row counts.
        digest=hashlib.sha256()
        for table,columns in [('tasks','id,state,updated'),('results','task,digest'),('peers','id,submitted,sequence')]:
            for row in db.execute('SELECT '+columns+' FROM '+table+' ORDER BY 1'):
                digest.update(canonical(list(row)).encode())
        return {'counts':counts,'revision':digest.hexdigest()}

    def reset_snapshot(self):
        with self.connection() as db:return self._reset_snapshot(db)

    def reset_survey(self, *, reset_id, expected):
        """Explicit operator reset: remove active work/credits after an external backup."""
        reset_id=key(reset_id)
        with self.connection(write=True) as db:
            previous=db.execute('SELECT payload FROM meta WHERE key=?',('fresh-reset:'+reset_id,)).fetchone()
            if previous:return json.loads(previous['payload'])
            if self._reset_snapshot(db)!=expected:raise Conflict('Survey work changed. Review a fresh reset plan.')
            for table in ('leases','checkpoints','dependencies','task_inputs','results','tasks','peers','cache_pins'):
                db.execute('DELETE FROM '+table)
            from .cache import Cache
            cache=Cache(self)
            for row in db.execute('SELECT * FROM cache').fetchall():cache._remove(db,row)
            # Old reset/restore records must not resurrect a removed generation.
            db.execute("DELETE FROM meta WHERE key LIKE 'reset:%' OR key LIKE 'restore:%' OR key LIKE 'run-generation:%' OR key='requested-targets' OR key='maintenance-error'")
            db.execute("INSERT OR REPLACE INTO meta VALUES('survey-generation',?)",(canonical(reset_id),))
            for row in db.execute('SELECT id,payload FROM targets').fetchall():
                target=json.loads(row['payload']);target.pop('eligibility',None)
                target['assessment']={'state':'screening','generation':reset_id,'reason':'Checking data suitability.'}
                db.execute('UPDATE targets SET payload=?,updated=? WHERE id=?',(canonical(target),self.clock(),row['id']))
                db.execute('INSERT INTO meta VALUES(?,?)',('run-generation:'+row['id'],canonical(reset_id)))
            audit={'id':reset_id,'at':self.clock(),'removed':expected['counts']}
            db.execute('INSERT INTO meta VALUES(?,?)',('fresh-reset:'+reset_id,canonical(audit)))
        return audit

    def reset_completed(self, *, expected_targets, reset_id, reason):
        """Fence old executors atomically, retaining every accepted result/credit.

        The operator supplies a reviewed target list. Replaying the same reset
        is harmless; new analyses never share the old generation identity.
        """
        reset_id=key(reset_id); identifiers=sorted({key(value) for value in expected_targets})
        with self.connection(write=True) as db:
            old=db.execute('SELECT payload FROM meta WHERE key=?',('reset:'+reset_id,)).fetchone()
            if old:return json.loads(old['payload'])
            audit={'id':reset_id,'at':self.clock(),'reason':str(reason)[:1000],'targets':[]}
            for identifier in identifiers:
                row=db.execute('SELECT payload FROM targets WHERE id=?',(identifier,)).fetchone()
                if not row:raise KeyError(identifier)
                previous=db.execute('SELECT payload FROM meta WHERE key=?',('run-generation:'+identifier,)).fetchone()
                generation=json.loads(previous['payload']) if previous else 'initial'
                counts=dict(db.execute('SELECT state,COUNT(*) FROM tasks WHERE target=? GROUP BY state',(identifier,)).fetchall())
                if not counts.get('complete'):raise ValueError('Only previously completed targets may be reset.')
                db.execute('DELETE FROM leases WHERE task IN (SELECT id FROM tasks WHERE target=?)',(identifier,))
                db.execute("UPDATE tasks SET state='superseded',updated=? WHERE target=? AND state!='complete'",
                           (self.clock(),identifier))
                db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('run-generation:'+identifier,canonical(reset_id)))
                target=json.loads(row['payload']);target['assessment']={'state':'measuring','generation':reset_id,
                    'reason':'Fresh analyses queued.'}
                db.execute('UPDATE targets SET payload=?,updated=? WHERE id=?',(canonical(target),self.clock(),identifier))
                audit['targets'].append({'id':identifier,'previous_generation':generation,'counts_before':counts})
            requested=db.execute("SELECT payload FROM meta WHERE key='requested-targets'").fetchone()
            queue=list(dict.fromkeys([*identifiers,*(json.loads(requested['payload']) if requested else [])]))
            db.execute("INSERT OR REPLACE INTO meta VALUES('requested-targets',?)",(canonical(queue),))
            db.execute('INSERT INTO meta VALUES(?,?)',('reset:'+reset_id,canonical(audit,RESULT_BYTES)))
        return audit

    def restore_reset(self,reset_id):
        """Select prior generations without removing any later accepted work."""
        reset_id=key(reset_id)
        with self.connection(write=True) as db:
            row=db.execute('SELECT payload FROM meta WHERE key=?',('reset:'+reset_id,)).fetchone()
            if not row:raise KeyError(reset_id)
            audit=json.loads(row['payload'])
            existing=db.execute('SELECT payload FROM meta WHERE key=?',('restore:'+reset_id,)).fetchone()
            if existing:return json.loads(existing['payload'])
            for target in audit['targets']:
                identifier=target['id']
                current=db.execute('SELECT payload FROM meta WHERE key=?',('run-generation:'+identifier,)).fetchone()
                if not current or json.loads(current['payload'])!=reset_id:
                    raise Conflict('A newer reset supersedes this restoration.')
                db.execute('DELETE FROM leases WHERE task IN (SELECT id FROM tasks WHERE target=?)',(identifier,))
                db.execute("UPDATE tasks SET state='superseded',updated=? WHERE target=? AND state!='complete'",(self.clock(),identifier))
                db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('run-generation:'+identifier,canonical(target['previous_generation'])))
                row=db.execute('SELECT payload FROM targets WHERE id=?',(identifier,)).fetchone()
                payload=json.loads(row['payload']);payload['assessment']={'state':'measuring','reason':'Restoring previous analysis generation.'}
                db.execute('UPDATE targets SET payload=?,updated=? WHERE id=?',(canonical(payload),self.clock(),identifier))
            restored={'reset':reset_id,'at':self.clock(),'targets':audit['targets']}
            db.execute('INSERT INTO meta VALUES(?,?)',('restore:'+reset_id,canonical(restored,RESULT_BYTES)))
        return restored

    def _expire(self, db):
        now = self.clock()
        db.execute("UPDATE tasks SET state='queued',updated=? WHERE id IN (SELECT task FROM leases WHERE expires<=?)", (now, now))
        db.execute('DELETE FROM leases WHERE expires<=?', (now,))
        db.execute('DELETE FROM cache_pins WHERE expires<=?', (now,))

    def expire(self):
        with self.connection(write=True) as db:
            self._expire(db)

    def retire_science(self,science):
        """Retain historical evidence while removing obsolete unstarted work."""
        with self.connection(write=True) as db:
            self._expire(db)
            db.execute("UPDATE tasks SET state='superseded',updated=? WHERE state='queued' AND json_extract(specification,'$.science')!=?",
                       (self.clock(),key(science)))
            db.execute("INSERT OR REPLACE INTO meta VALUES('active-science',?)",(canonical(science),))

    def register(self, peer, instance, *, sequence, capabilities, memory_bytes,
                 input_bytes, slots=1, takeover=False):
        peer, instance = uuid(peer), uuid(instance)
        if not isinstance(sequence, int) or not 0 <= sequence < 2**53:
            raise ValueError('Invalid message sequence.')
        if not 1 <= slots <= 8 or not 1 <= memory_bytes <= 64*1024**3 or not 1 <= input_bytes <= 1024**3:
            raise ValueError('Invalid computer capacity.')
        if not isinstance(capabilities, list) or len(capabilities) > 8 or any(
                not isinstance(c, str) or not re.fullmatch(r'[a-z][a-z0-9-]{0,63}', c) for c in capabilities):
            raise ValueError('Invalid computer capabilities.')
        now = self.clock()
        with self.connection(write=True) as db:
            self._expire(db)
            old = db.execute('SELECT * FROM peers WHERE id=?', (peer,)).fetchone()
            if old and old['instance'] != instance and old['active'] and old['seen'] > now-LEASE_SECONDS and not takeover:
                raise Conflict('Contribution is active in another tab. Move it here explicitly.')
            if old and old['instance'] == instance and sequence <= old['sequence']:
                raise Conflict('This control message was superseded.')
            if old and old['instance'] != instance:
                self._release_peer(db, peer)
            db.execute('''INSERT INTO peers(id,instance,sequence,active,seen,capabilities,memory_bytes,input_bytes,slots)
                VALUES(?,?,?,1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET instance=excluded.instance,
                sequence=excluded.sequence,active=1,seen=excluded.seen,capabilities=excluded.capabilities,
                memory_bytes=excluded.memory_bytes,input_bytes=excluded.input_bytes,slots=excluded.slots''',
                (peer, instance, sequence, now, canonical(sorted(set(capabilities))), memory_bytes, input_bytes, slots))

    @staticmethod
    def _release_peer(db, peer):
        db.execute("UPDATE tasks SET state='queued' WHERE id IN (SELECT task FROM leases WHERE peer=?)", (peer,))
        db.execute('DELETE FROM leases WHERE peer=?', (peer,))

    def pause(self, peer, instance, *, sequence):
        peer, instance = uuid(peer), uuid(instance)
        with self.connection(write=True) as db:
            old = db.execute('SELECT * FROM peers WHERE id=?', (peer,)).fetchone()
            if not old or old['instance'] != instance or sequence <= old['sequence']:
                raise Conflict('This control message was superseded.')
            db.execute('UPDATE peers SET active=0,sequence=?,seen=? WHERE id=?', (sequence,self.clock(),peer))
            self._release_peer(db, peer)

    def claim(self, peer, instance, *, science=None, maximum_task_memory=None):
        peer, instance = uuid(peer), uuid(instance)
        now = self.clock()
        with self.connection(write=True) as db:
            self._expire(db)
            runner = db.execute('SELECT * FROM peers WHERE id=? AND instance=? AND active=1', (peer, instance)).fetchone()
            if not runner or runner['seen'] <= now-LEASE_SECONDS:
                raise Conflict('Start or resume contribution to request work.')
            used = db.execute('''SELECT COUNT(*),COALESCE(SUM(t.memory_bytes),0),COALESCE(SUM(t.input_bytes),0) FROM leases l
                JOIN tasks t ON l.task=t.id WHERE l.peer=?''', (peer,)).fetchone()
            if used[0] >= runner['slots']:
                return None
            capabilities = json.loads(runner['capabilities'])
            if not capabilities:
                return None
            # Resume saved computation first, then finish runnable stages for
            # the earliest planet already under way. Stage priority only sorts
            # work within that planet; it must not promote a fresh planet's fit
            # over an earlier planet's controls. Match science and generation so
            # historical results cannot give a reset analysis a head start.
            ready=f'''t.state='queued' AND t.not_before<=?
                AND t.capability IN ({','.join('?' for _ in capabilities)})
                AND (? IS NULL OR json_extract(t.specification,'$.science')=?)
                AND t.memory_bytes<=? AND t.input_bytes<=? AND (t.exclude_peer IS NULL OR t.exclude_peer!=?)
                AND NOT EXISTS(SELECT 1 FROM dependencies d JOIN tasks p ON d.parent=p.id
                  WHERE d.task=t.id AND p.state!='complete')'''
            parameters=(now,*capabilities,science,science,min(max(0,runner['memory_bytes']-used[1]),
                runner['memory_bytes'] if maximum_task_memory is None else max(0,int(maximum_task_memory))),
                max(0,runner['input_bytes']-used[2]),peer)
            order='ORDER BY t.priority DESC,t.created,t.id LIMIT 1'
            row=db.execute(f'''SELECT t.* FROM checkpoints saved CROSS JOIN tasks t ON t.id=saved.task
                WHERE {ready} {order}''',parameters).fetchone()
            if row is None:
                started=db.execute('''SELECT s.target,json_extract(s.specification,'$.science') AS science,
                    COALESCE(json_extract(s.specification,'$.configuration.generation'),'initial') AS generation,
                    MIN(e.started_at) AS since
                    FROM (
                        SELECT task,created AS started_at FROM results
                        UNION ALL SELECT task,updated FROM checkpoints
                        UNION ALL SELECT l.task,a.updated FROM leases l CROSS JOIN tasks a ON a.id=l.task
                    ) e CROSS JOIN tasks s ON s.id=e.task
                    WHERE (? IS NULL OR json_extract(s.specification,'$.science')=?)
                    GROUP BY s.target,science,generation ORDER BY since,s.target,science,generation''',
                    (science,science)).fetchall()
                # Look within each started planet's small indexed task list,
                # instead of sorting every untouched archive task on each poll.
                for target in started:
                    row=db.execute(f'''SELECT t.* FROM tasks t INDEXED BY tasks_target
                        WHERE t.target=? AND json_extract(t.specification,'$.science')=?
                        AND COALESCE(json_extract(t.specification,'$.configuration.generation'),'initial')=?
                        AND {ready} {order}''',
                        (target['target'],target['science'],target['generation'],*parameters)).fetchone()
                    if row is not None:break
            if row is None:
                row=db.execute(f'SELECT t.* FROM tasks t WHERE {ready} {order}',parameters).fetchone()
            if not row:
                return None
            attempt = str(uuid4())
            db.execute('INSERT INTO leases VALUES(?,?,?,?,?,0)', (row['id'],peer,instance,attempt,now+LEASE_SECONDS))
            db.execute("UPDATE tasks SET state='leased',attempts=attempts+1,updated=? WHERE id=?", (now,row['id']))
            return self._assignment(db, row['id'])

    @staticmethod
    def _assignment(db, identifier):
        row = db.execute('''SELECT t.*,l.attempt,l.expires,l.progress FROM tasks t JOIN leases l ON t.id=l.task
                            WHERE t.id=?''', (identifier,)).fetchone()
        if not row:
            return None
        checkpoint = db.execute('SELECT revision,payload FROM checkpoints WHERE task=?', (identifier,)).fetchone()
        return {'id': row['id'], 'attempt': row['attempt'], 'expires': row['expires'],
                'specification': json.loads(row['specification']), 'memory_bytes': row['memory_bytes'],
                'input_bytes': row['input_bytes'], 'progress': row['progress'],
                'checkpoint': {'revision': checkpoint['revision'], 'data': json.loads(checkpoint['payload'])} if checkpoint else None}

    def assignments(self, peer, instance):
        with self.connection() as db:
            rows = db.execute('SELECT task FROM leases WHERE peer=? AND instance=? AND expires>?',
                              (uuid(peer),uuid(instance),self.clock())).fetchall()
            return [self._assignment(db,row['task']) for row in rows]

    def _owns(self, db, task, peer, instance, attempt):
        lease = db.execute('SELECT * FROM leases WHERE task=? AND peer=? AND instance=? AND attempt=? AND expires>?',
                           (key(task),uuid(peer),uuid(instance),uuid(attempt),self.clock())).fetchone()
        if not lease:
            raise Conflict('This assignment expired or was reassigned.')
        return lease

    def heartbeat(self, peer, instance, *, sequence, work=()):
        """Only listed, correctly fenced attempts are renewed, never stale tasks."""
        peer, instance = uuid(peer), uuid(instance)
        if not isinstance(sequence, int) or not 0 <= sequence < 2**53 or len(work) > 8:
            raise ValueError('Invalid heartbeat.')
        with self.connection(write=True) as db:
            self._expire(db)
            runner = db.execute('SELECT * FROM peers WHERE id=? AND instance=? AND active=1', (peer,instance)).fetchone()
            if not runner or sequence <= runner['sequence']:
                raise Conflict('This control message was superseded.')
            now = self.clock()
            for item in work:
                progress = float(item.get('progress',0))
                if not math.isfinite(progress) or not 0 <= progress <= 100:
                    raise ValueError('Invalid progress.')
                try:
                    self._owns(db,item['id'],peer,instance,item['attempt'])
                except Conflict:
                    # Acceptance can race the next heartbeat or its response
                    # can be lost. An exact immutable receipt needs no renewal;
                    # do not cancel the runner's other valid slots for that race.
                    accepted=db.execute('SELECT 1 FROM results WHERE task=? AND peer=? AND instance=? AND attempt=?',
                        (key(item['id']),peer,instance,uuid(item['attempt']))).fetchone()
                    unusable=db.execute("SELECT 1 FROM tasks WHERE id=? AND state='unusable'",(key(item['id']),)).fetchone()
                    if accepted or unusable:continue
                    raise
                db.execute('UPDATE leases SET expires=?,progress=MAX(progress,?) WHERE task=?',
                           (now+LEASE_SECONDS,progress,item['id']))
            db.execute('UPDATE peers SET sequence=?,seen=? WHERE id=?', (sequence,now,peer))

    def checkpoint(self, task, peer, instance, attempt, *, revision, data):
        if not isinstance(revision, int) or not 0 <= revision < 2**53:
            raise ValueError('Invalid checkpoint revision.')
        payload = canonical(data, CHECKPOINT_BYTES)
        with self.connection(write=True) as db:
            self._owns(db,task,peer,instance,attempt)
            old = db.execute('SELECT * FROM checkpoints WHERE task=?', (task,)).fetchone()
            if old and (revision < old['revision'] or revision == old['revision'] and payload != old['payload']):
                raise Conflict('This checkpoint was superseded.')
            db.execute('INSERT OR REPLACE INTO checkpoints VALUES(?,?,?,?)', (task,revision,payload,self.clock()))
            db.execute('UPDATE leases SET expires=? WHERE task=?', (self.clock()+LEASE_SECONDS,task))

    def complete(self, task, peer, instance, attempt, result):
        """Call only after boundary/scientific validation; no claims are inferred here."""
        task, peer, instance, attempt = key(task), uuid(peer), uuid(instance), uuid(attempt)
        payload = canonical(result, RESULT_BYTES)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        with self.connection(write=True) as db:
            old = db.execute('SELECT * FROM results WHERE task=?', (task,)).fetchone()
            if old:
                if (old['peer'],old['instance'],old['attempt'],old['digest']) != (peer,instance,attempt,digest):
                    raise Conflict('A different result is already recorded.')
                return {'accepted':True, 'duplicate':True, 'sha256':digest}
            self._owns(db,task,peer,instance,attempt)
            now = self.clock()
            db.execute('INSERT INTO results VALUES(?,?,?,?,?,?,?)', (task,peer,instance,attempt,digest,payload,now))
            db.execute("UPDATE tasks SET state='complete',updated=?,error=NULL WHERE id=?", (now,task))
            db.execute('UPDATE peers SET submitted=submitted+1 WHERE id=?', (peer,))
            db.execute('DELETE FROM leases WHERE task=?', (task,))
            db.execute('DELETE FROM checkpoints WHERE task=?', (task,))
        return {'accepted':True, 'duplicate':False, 'sha256':digest}

    def reject_measurement(self, task, peer, instance, attempt, reason):
        """Record a server-verified unusable input without inventing a result/credit."""
        with self.connection(write=True) as db:
            self._owns(db,task,peer,instance,attempt)
            row=db.execute('SELECT stage FROM tasks WHERE id=?',(task,)).fetchone()
            if row['stage']!='measure':raise ValueError('Only an input measurement can be excluded.')
            db.execute("UPDATE tasks SET state='unusable',updated=?,error=? WHERE id=?",
                       (self.clock(),str(reason)[:1000],task))
            db.execute('DELETE FROM leases WHERE task=?',(task,))

    def release(self, task, peer, instance, attempt, *, error='', retry_after=0):
        if not math.isfinite(retry_after) or not 0 <= retry_after <= 86400:
            raise ValueError('Invalid retry delay.')
        with self.connection(write=True) as db:
            self._owns(db,task,peer,instance,attempt)
            db.execute("UPDATE tasks SET state='queued',updated=?,not_before=?,error=? WHERE id=?",
                       (self.clock(),self.clock()+retry_after,str(error)[:1000],task))
            db.execute('DELETE FROM leases WHERE task=?', (task,))

    def result(self, task):
        with self.connection() as db:
            row = db.execute('SELECT payload FROM results WHERE task=?', (key(task),)).fetchone()
        return json.loads(row['payload']) if row else None

    def recent_results(self, peer, limit=10, *, historical=False):
        with self.connection() as db:
            rows = db.execute('''SELECT r.task AS id,t.target,p.name,t.stage,r.created AS completed_at,
                json_extract(r.payload,'$.measurement.sector') AS sector,
                COALESCE(json_extract(r.payload,'$.measurement.state'),json_extract(r.payload,'$.fit.state')) AS outcome '''+
                _RESULT_SCOPE+' JOIN targets p ON p.id=t.target WHERE r.peer=? AND '+
                ('NOT ' if historical else '')+_CURRENT_RESULT+' ORDER BY r.created DESC,r.task LIMIT ?',
                (uuid(peer),max(1,min(20,limit)))).fetchall()
        return [dict(row) for row in rows]

    def completed_runs(self, *, search='', offset=0, limit=30):
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError('Invalid results page.')
        pattern='%'+search[:100].replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
        source=(_RESULT_SCOPE+" JOIN targets p ON p.id=t.target WHERE t.stage IN ('measure','diagnostics','joint','independent') AND "+
                _CURRENT_RESULT+' AND '+_ELIGIBLE_TARGET+" AND p.name LIKE ? ESCAPE '\\'")
        with self.connection() as db:
            total=db.execute('SELECT COUNT(*) '+source,(pattern,)).fetchone()[0]
            rows=db.execute('''SELECT r.task AS id,t.target,p.name,t.stage,r.created AS completed_at,
                json_extract(r.payload,'$.measurement.sector') AS sector,
                COALESCE(json_extract(r.payload,'$.measurement.state'),json_extract(r.payload,'$.fit.state')) AS outcome '''+
                source+' ORDER BY r.created DESC,r.task LIMIT ? OFFSET ?',(pattern,limit,offset)).fetchall()
        return {'total':total,'runs':[dict(row) for row in rows]}

    def summary(self):
        with self.connection() as db:
            return {'targets':db.execute('SELECT COUNT(*) FROM targets p WHERE '+_ELIGIBLE_TARGET).fetchone()[0],
                    'catalogue_targets':db.execute('SELECT COUNT(*) FROM targets').fetchone()[0],
                    'tasks':dict(db.execute('SELECT state,COUNT(*) FROM tasks GROUP BY state').fetchall()),
                    'contributors_online':db.execute('SELECT COUNT(*) FROM peers WHERE active=1 AND seen>?',
                                                    (self.clock()-45,)).fetchone()[0],
                    'completed_contributions':db.execute('SELECT COUNT(*) FROM results').fetchone()[0],
                    'current_completed_contributions':db.execute('SELECT COUNT(*) '+_RESULT_SCOPE+' WHERE '+_CURRENT_RESULT).fetchone()[0]}
