"""Rebuildable SQLite index and durable work leases for immutable discovery evidence.

JSON evidence is authoritative. Atomic JSON writes update this index; startup
reconciliation repairs a crash between those two commits. No production database
schema is involved. Reads never walk the historical evidence tree.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from threading import RLock
import time

SHARED_OWNER = '00000000-0000-4000-8000-000000000001'
ACTIVE = ('queued', 'running', 'paused')
SCIENCE_VERSION = 'discovery-2'
_lock = RLock()
_ready = set()


def _root():
    from .archive import root
    return root()


def _schema(db):
    db.executescript('''
      CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, owner TEXT, shared INTEGER,
        operation TEXT, state TEXT, created REAL, updated REAL, ready REAL DEFAULT 0,
        request_key TEXT, parent TEXT, path TEXT UNIQUE, payload TEXT, reconciled INTEGER DEFAULT 0);
      CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(state,operation,ready,created);
      CREATE INDEX IF NOT EXISTS jobs_owner ON jobs(owner,created DESC);
      CREATE INDEX IF NOT EXISTS jobs_key ON jobs(request_key,state);
      CREATE INDEX IF NOT EXISTS jobs_children ON jobs(parent,operation,state);
      CREATE INDEX IF NOT EXISTS jobs_reconcile ON jobs(operation,reconciled);
      CREATE INDEX IF NOT EXISTS jobs_operation ON jobs(operation,state,created);
      CREATE INDEX IF NOT EXISTS jobs_evidence_cache ON jobs(shared,
        COALESCE(json_extract(payload,'$.evidence_cache.state'),'ready'),state,created);
      CREATE INDEX IF NOT EXISTS jobs_investigation_scan ON jobs(state,updated,id);
      CREATE TABLE IF NOT EXISTS entries(path TEXT PRIMARY KEY, owner TEXT, job TEXT, tic TEXT,
        sector INTEGER, state TEXT, updated REAL, completed REAL, watch_due REAL,
        followup_due REAL, recheck_due REAL, monitoring INTEGER, incomplete INTEGER,
        shared INTEGER, payload TEXT);
      CREATE INDEX IF NOT EXISTS entries_owner ON entries(owner,updated DESC);
      CREATE INDEX IF NOT EXISTS entries_updated ON entries(updated DESC);
      CREATE INDEX IF NOT EXISTS entries_job ON entries(job);
      CREATE INDEX IF NOT EXISTS entries_watch ON entries(monitoring,watch_due);
      CREATE INDEX IF NOT EXISTS entries_followup ON entries(monitoring,followup_due);
      CREATE INDEX IF NOT EXISTS entries_recheck ON entries(state,recheck_due);
      CREATE INDEX IF NOT EXISTS entries_tic ON entries(tic,sector);
      CREATE TABLE IF NOT EXISTS signals(path TEXT, rank TEXT, key TEXT, base_group TEXT,
        base_review TEXT, monitoring INTEGER, PRIMARY KEY(path,rank));
      CREATE INDEX IF NOT EXISTS signals_path ON signals(path);
      CREATE TABLE IF NOT EXISTS summaries(owner TEXT PRIMARY KEY,payload TEXT);
      CREATE TABLE IF NOT EXISTS reviews(owner TEXT, job TEXT, key TEXT, disposition TEXT,
        PRIMARY KEY(owner,job,key));
      CREATE TABLE IF NOT EXISTS products(identity TEXT PRIMARY KEY,tic TEXT,sector INTEGER,
        source TEXT,updated REAL,payload TEXT);
      CREATE INDEX IF NOT EXISTS products_target ON products(tic,sector);
      CREATE TABLE IF NOT EXISTS stars(tic TEXT PRIMARY KEY,known_count INTEGER,payload TEXT,updated REAL);
      CREATE TABLE IF NOT EXISTS coverage(job TEXT,tic TEXT,config TEXT,product TEXT,PRIMARY KEY(job,tic,product));
      CREATE INDEX IF NOT EXISTS coverage_lookup ON coverage(tic,config,product,job);
      CREATE TABLE IF NOT EXISTS reference_coverage(job TEXT,tic TEXT,sector INTEGER,PRIMARY KEY(job,tic,sector));
      CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY,device INTEGER,inode INTEGER,size INTEGER);
      CREATE INDEX IF NOT EXISTS files_inode ON files(device,inode);
      CREATE TABLE IF NOT EXISTS blocks(device INTEGER,inode INTEGER,size INTEGER,refs INTEGER,
        PRIMARY KEY(device,inode));
      CREATE TABLE IF NOT EXISTS reservations(job TEXT PRIMARY KEY,bytes INTEGER,updated REAL);
      CREATE TABLE IF NOT EXISTS leases(job TEXT PRIMARY KEY,worker TEXT,expires REAL);
      CREATE TABLE IF NOT EXISTS outbox(key TEXT PRIMARY KEY,owner TEXT,request TEXT,created REAL,job TEXT);
      CREATE INDEX IF NOT EXISTS outbox_pending ON outbox(job,created);
      CREATE TABLE IF NOT EXISTS source_retries(parent TEXT PRIMARY KEY,owner TEXT,config TEXT,
        job TEXT,attempts INTEGER,due REAL,created REAL);
      CREATE INDEX IF NOT EXISTS source_retry_due ON source_retries(due);
      CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);
      INSERT OR IGNORE INTO meta VALUES('evidence_bytes','0');
    ''')


@contextmanager
def connection():
    base = _root()
    path = base / 'ledger.sqlite3'
    if not path.exists(): _ready.discard(str(path.resolve()))
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA busy_timeout=15000')
    key = str(path.resolve())
    try:
        with _lock:
            if key not in _ready:
                db.execute('PRAGMA journal_mode=WAL')
                _schema(db)
                if not db.execute("SELECT 1 FROM meta WHERE key='initialized'").fetchone():
                    _reconcile(db, base)
                db.commit()
                _ready.add(key)
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def request_key(request):
    """Product revisions and science choices participate; UI/queue state does not."""
    from .archive import product_identity
    fields = ('targets', 'sectors', 'source', 'period_min', 'period_max', 'trend_days',
              'mask_known', 'operation', 'parent_job', 'checks_job', 'recheck_basis',
              'monitoring_policy_version', 'covariance_policy_version', 'covariance_only',
              'initial_followup', 'search_mode', 'combined_search', 'max_signals',
              'source_stage_version', 'source_config_sha256', 'source_retry_day',
              'investigation_id', 'source_hash', 'rank', 'investigation_version', 'cache_rebuild_of', 'local_only')
    payload = {k: request[k] for k in fields if k in request}
    if request.get('extended_search'):
        payload['extended_search'] = True
    payload['operation'] = request.get('operation', 'search')
    payload['science_version'] = request.get('science_version', SCIENCE_VERSION)
    payload['products'] = sorted(product_identity(p) for p in request.get('products', []))
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _signal_group(signal):
    review = signal.get('review', {}).get('disposition', 'unreviewed')
    if review == 'follow-up': return 'shortlist'
    if review == 'rejected': return 'screened'
    if review == 'known' or (signal.get('status') == 'known' and not signal.get('followup_eligible')): return 'reported'
    if signal.get('catalog_class') == 'binary': return 'reported'
    if signal.get('catalog_class') == 'unresolved': return 'incomplete'
    if signal.get('status') == 'concern': return 'screened'
    if signal.get('flux_status') == 'clear' and signal.get('catalog_status') == 'checked': return 'shortlist'
    return 'incomplete'


def _track(db, path):
    path = Path(path)
    old = db.execute('SELECT * FROM files WHERE path=?', (str(path),)).fetchone()
    try:
        stat = path.stat() if not path.is_symlink() else None
    except FileNotFoundError:
        stat = None
    if old and stat and (old['device'], old['inode'], old['size']) == (stat.st_dev, stat.st_ino, stat.st_size):
        return
    delta = 0
    if old:
        block = db.execute('SELECT * FROM blocks WHERE device=? AND inode=?', (old['device'], old['inode'])).fetchone()
        if block and block['refs'] == 1:
            delta -= block['size']
            db.execute('DELETE FROM blocks WHERE device=? AND inode=?', (old['device'], old['inode']))
        elif block:
            db.execute('UPDATE blocks SET refs=refs-1 WHERE device=? AND inode=?', (old['device'], old['inode']))
        db.execute('DELETE FROM files WHERE path=?', (str(path),))
    if stat and path.is_file():
        block = db.execute('SELECT * FROM blocks WHERE device=? AND inode=?', (stat.st_dev, stat.st_ino)).fetchone()
        if block:
            delta += stat.st_size - block['size']
            db.execute('UPDATE blocks SET refs=refs+1,size=? WHERE device=? AND inode=?', (stat.st_size, stat.st_dev, stat.st_ino))
        else:
            delta += stat.st_size
            db.execute('INSERT INTO blocks VALUES(?,?,?,1)', (stat.st_dev, stat.st_ino, stat.st_size))
        db.execute('INSERT INTO files VALUES(?,?,?,?)', (str(path), stat.st_dev, stat.st_ino, stat.st_size))
    if delta:
        db.execute("UPDATE meta SET value=CAST(value AS INTEGER)+? WHERE key='evidence_bytes'", (delta,))


def _notify(db, path, data):
    path = Path(path)
    parts = path.relative_to(_root()).parts
    if any(p.startswith('.') for p in parts):
        return
    if path.name == 'job.json' and 'jobs' in parts and isinstance(data, dict) and data.get('id'):
        shared = bool(data.get('shared') or parts[0] == 'shared')
        old = db.execute('SELECT state,reconciled FROM jobs WHERE id=?', (data['id'],)).fetchone()
        reconciled = old['reconciled'] if old and old['state'] == data.get('state') else 0
        db.execute('''INSERT OR REPLACE INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (data['id'], data.get('owner', SHARED_OWNER if shared else parts[1]), int(shared), data.get('operation', 'search'),
             data.get('state'), data.get('created_at', 0), time.time(), data.get('capacity_retry_at', 0), data.get('request_key', ''),
             data.get('parent_job'), str(path), json.dumps(data), reconciled,))
        if data.get('state') == 'complete' and data.get('operation','search') == 'search' and not data.get('cache_rebuild_of'):
            from .compression import result_documents
            try:
                for name, result in result_documents(path.parent):
                    _index_coverage(db, data, result)
                    # Cold results also rebuild this disposable lookup cache, but
                    # reading an old snapshot must not make its age look newer.
                    db.execute('''INSERT INTO stars VALUES(?,?,?,?) ON CONFLICT(tic) DO UPDATE SET
                        known_count=MAX(stars.known_count,excluded.known_count),
                        payload=CASE WHEN excluded.updated>stars.updated THEN excluded.payload ELSE stars.payload END,
                        updated=MAX(stars.updated,excluded.updated)''',
                        (str(result['tic']), len(result.get('known', {}).get('signals', [])),
                         json.dumps(result.get('star', {})), data.get('completed_at', data.get('created_at', 0))))
            except (OSError, ValueError, KeyError):
                pass
        if data.get('operation') == 'source' and data.get('parent_job') and 'source_retry_after' in data:
            db.execute('''INSERT INTO source_retries VALUES(?,?,?,?,?,?,?) ON CONFLICT(parent) DO UPDATE SET
              owner=excluded.owner,config=excluded.config,job=excluded.job,attempts=excluded.attempts,
              due=excluded.due,created=excluded.created WHERE excluded.created>=source_retries.created''',
              (data['parent_job'],data['owner'],data.get('source_config_sha256',''),data['id'],
               data.get('source_retry_attempt',0),data['source_retry_after'],data.get('created_at',0)))
    elif path.name.startswith('result-') and isinstance(data,dict) and data.get('tic'):
        known_count = len(data.get('known',{}).get('signals',[]))
        db.execute('''INSERT INTO stars VALUES(?,?,?,?) ON CONFLICT(tic) DO UPDATE SET
           known_count=MAX(stars.known_count,excluded.known_count),payload=excluded.payload,updated=excluded.updated''',
           (str(data['tic']),known_count,json.dumps(data.get('star',{})),time.time()))
    elif path.parent.name == 'entries' and isinstance(data, dict):
        shared = parts[0] == 'shared'
        owner = SHARED_OWNER if shared else parts[1]
        before = _cached_before(db,str(path),owner,shared)
        data = json.loads(json.dumps(data))
        signals = data.get('signals', [])
        job_folder = (_root()/'shared'/'jobs' if shared else _root()/'jobs'/owner) / data.get('latest_recheck',data.get('job_id',''))
        result_path = job_folder / f"result-{data.get('tic','')}.json"
        result = None
        if any('catalog_status' not in signal or 'followup_eligible' not in signal for signal in signals):
            try:
                from .compression import result_documents
                result = next((payload for name, payload in result_documents(job_folder) if name == result_path.name), None)
                if result is None:
                    raise FileNotFoundError(result_path)
                from .survey import catalog_signal
                checks = result.get('known',{}).get('checks',[])
                for item in signals:
                    item.setdefault('catalog_status','checked' if checks and all(c['status']=='checked' for c in checks) else 'incomplete')
                    candidate = next((c for c in result.get('candidates',[]) if c.get('rank') == item.get('rank')),None)
                    if candidate: item.update(**catalog_signal(data.get('tic'), candidate))
            except (OSError, ValueError, KeyError): pass
        recheck_due = data.get('recheck_after',0)
        from .covariance.policy import needs_repair as covariance_repair, VERSION as COVARIANCE_VERSION
        if data.get('covariance_policy_attempted') != COVARIANCE_VERSION and result_path.exists():
            try:
                result = result or json.loads(result_path.read_text())
                if covariance_repair(result): recheck_due = data.get('covariance_retry_at', 0)
            except (OSError,ValueError,KeyError): pass
        if recheck_due > time.time():
            from .vetting_policy import needs_update, VERSION
            if data.get('monitoring_policy_attempted',0) < VERSION and result_path.exists():
                try:
                    result = result or json.loads(result_path.read_text())
                    if needs_update(result): recheck_due = 0
                except (OSError,ValueError,KeyError): pass
        monitoring = any(s.get('followup_eligible') or s.get('status') == 'review' or s.get('review', {}).get('disposition') == 'follow-up' for s in signals)
        completed = data.get('completed_at', 0)
        followup_due = data.get('followup_retry_at', 0) if data.get('new_sectors') or data.get('initial_followup_pending') else 1e30
        db.execute('INSERT OR REPLACE INTO entries VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (str(path), owner, data.get('job_id'), str(data.get('tic', '')), data.get('sector', 0), data.get('state'),
             path.stat().st_mtime if path.exists() else time.time(), completed, data.get('watch_checked_at', completed) + 86400,
             followup_due, recheck_due, int(monitoring),
             int(data.get('state') in ('failed', 'cancelled') or bool(data.get('errors'))), int(shared), json.dumps(data)))
        db.execute('DELETE FROM signals WHERE path=?', (str(path),))
        for i, s in enumerate(signals):
            review = s.get('review', {}).get('disposition', 'unreviewed')
            monitor = review == 'follow-up' or (review == 'unreviewed' and bool(s.get('followup_eligible') or s.get('status') == 'review'))
            db.execute('INSERT INTO signals VALUES(?,?,?,?,?,?)', (str(path), str(i), f"{s.get('tic', data.get('tic',''))}:{s.get('rank', i)}", _signal_group(s), review, int(monitor)))
        if data.get('reused'):
            db.execute('DELETE FROM summaries')
        else:
            _cached_after(db,str(path),before)
    elif path.parent.name == 'reviews' and isinstance(data, dict):
        review_paths = [row[0] for row in db.execute('SELECT path FROM entries WHERE job=?',(path.stem,))]
        before_reviews = {p:_cached_before(db,p,parts[1],False) for p in review_paths}
        db.execute('DELETE FROM reviews WHERE owner=? AND job=?', (parts[1], path.stem))
        db.executemany('INSERT INTO reviews VALUES(?,?,?,?)', [(parts[1], path.stem, key, value.get('disposition', 'unreviewed')) for key, value in data.items()])
        for p,before in before_reviews.items(): _cached_after(db,p,before)
    if parts[0] in ('jobs', 'shared', 'surveys', 'artifacts'):
        _track(db, path)


def notify_json(path, payload):
    path = Path(path)
    try:
        base = Path(os.environ.get('EXOPLANET_WORLD_WORK_ROOT',os.environ.get('EXORELAY_WORK_ROOT','/work'))) / 'discovery'
        parts = path.resolve().relative_to(base.resolve()).parts
    except ValueError:
        return
    if not parts or parts[0] not in ('jobs', 'shared', 'surveys', 'artifacts'):
        return
    with connection() as db:
        db.execute('BEGIN IMMEDIATE')
        _notify(db, path, payload)


def track_file(path):
    """Account one published/deleted evidence file without a directory scan."""
    path = Path(path)
    try:
        parts = path.resolve().relative_to(_root().resolve()).parts
    except ValueError:
        return
    if parts and parts[0] in ('jobs','shared','surveys','artifacts') and not any(p.startswith('.') for p in parts):
        with connection() as db:
            db.execute('BEGIN IMMEDIATE')
            _track(db,path)


def track_files(paths):
    """Publish a lossless storage transition in one index transaction."""
    base = _root().resolve()
    with connection() as db:
        db.execute('BEGIN IMMEDIATE')
        for path in map(Path, paths):
            if not path.resolve().is_relative_to(base):
                raise ValueError('Evidence accounting path is outside Discovery.')
            _track(db, path)


@contextmanager
def writer_barrier():
    """Suspend a child only while it cannot hold the shared index writer lock."""
    with connection() as db:
        db.execute('BEGIN IMMEDIATE')
        yield


def _reconcile(db, base):
    # Explicit startup/recovery operation; never on the status hot path.
    # SQLite's small default page cache repeatedly spills the same B-tree pages
    # while rebuilding a large evidence index. Bound temporary rebuild memory
    # to 256 MiB, then restore the connection's ordinary cache policy.
    previous = db.execute('PRAGMA cache_size').fetchone()[0]
    db.execute('PRAGMA cache_size=-262144')
    try:
        _reconcile_rows(db, base)
    finally:
        db.execute(f'PRAGMA cache_size={int(previous)}')


def _reconcile_rows(db, base):
    db.execute('DELETE FROM reference_coverage'); db.execute('DELETE FROM coverage'); db.execute('DELETE FROM summaries'); db.execute('DELETE FROM jobs'); db.execute('DELETE FROM entries'); db.execute('DELETE FROM signals'); db.execute('DELETE FROM reviews')
    db.execute('DELETE FROM files'); db.execute('DELETE FROM blocks'); db.execute('DELETE FROM source_retries')
    db.execute("UPDATE meta SET value='0' WHERE key='evidence_bytes'")
    for folder in ('jobs', 'shared', 'surveys', 'artifacts'):
        for path in (base / folder).rglob('*'):
            if not path.is_file() or path.is_symlink(): continue
            if path.suffix == '.json' and (path.name == 'job.json' or path.parent.name in ('entries', 'reviews')):
                try: _notify(db, path, json.loads(path.read_text()))
                except (ValueError, KeyError, OSError): pass
            _track(db, path)
    db.execute("UPDATE jobs SET reconciled=1 WHERE operation='search' AND state NOT IN ('queued','running','paused') AND EXISTS(SELECT 1 FROM entries e WHERE e.job=jobs.id)")
    db.execute('DELETE FROM reservations'); db.execute('DELETE FROM leases')
    db.execute("INSERT OR REPLACE INTO meta VALUES('initialized',?)", (str(time.time()),))


def reconcile():
    with connection() as db:
        _reconcile(db, _root())


def jobs(owner=None, shared=None, state=None, operation=None, pending_reconcile=False, limit=None, parent=None, newest=False):
    clauses, args = [], []
    if owner is not None: clauses.append('owner=?'); args.append(str(owner))
    if shared is not None: clauses.append('shared=?'); args.append(int(shared))
    if state:
        states = [state] if isinstance(state, str) else list(state)
        clauses.append('state IN (' + ','.join('?' for _ in states) + ')'); args.extend(states)
    if operation: clauses.append('operation=?'); args.append(operation)
    if parent is not None: clauses.append('parent=?'); args.append(str(parent))
    if pending_reconcile: clauses.append('reconciled=0')
    query = 'SELECT * FROM jobs' + (' WHERE ' + ' AND '.join(clauses) if clauses else '') + (' ORDER BY created DESC' if newest else ' ORDER BY created')
    if limit: query += ' LIMIT ?'; args.append(limit)
    with connection() as db:
        return [dict(row) | {'data': json.loads(row['payload'])} for row in db.execute(query, args)]


def job_count(owner=None, active=False, manual=False, since=None):
    clauses, args = [], []
    if owner is not None: clauses.append('owner=?'); args.append(str(owner))
    if active: clauses.append("state IN ('queued','running','paused')")
    if manual: clauses.append("json_extract(payload,'$.survey') IS NOT 1")
    if since is not None: clauses.append('created>?'); args.append(since)
    with connection() as db:
        return db.execute('SELECT COUNT(*) FROM jobs' + (' WHERE ' + ' AND '.join(clauses) if clauses else ''), args).fetchone()[0]


def fresh_search_count():
    """Active shared survey searches of new stars: not follow-up stages or detail rebuilds."""
    with connection() as db:
        return db.execute("SELECT COUNT(*) FROM jobs WHERE shared=1 AND operation='search' AND parent IS NULL "
            "AND state IN ('queued','running','paused') AND json_extract(payload,'$.survey')=1 "
            "AND json_extract(payload,'$.cache_rebuild_of') IS NULL").fetchone()[0]


def descendant_jobs(parent, limit=100):
    """Bounded indexed traversal keeps root views aware of later pipeline stages."""
    with connection() as db:
        rows = db.execute('''WITH RECURSIVE descendants(id) AS (
          SELECT id FROM jobs WHERE parent=? UNION
          SELECT j.id FROM jobs j JOIN descendants d ON j.parent=d.id)
          SELECT j.* FROM jobs j JOIN descendants d ON d.id=j.id
          ORDER BY j.created DESC LIMIT ?''',(str(parent),limit))
        return [dict(row) | {'data':json.loads(row['payload'])} for row in rows]


def mark_reconciled(job):
    with connection() as db: db.execute('UPDATE jobs SET reconciled=1 WHERE id=?', (job,))


def forget_job(job):
    job = str(job)
    with connection() as db:
        row = db.execute('SELECT path FROM jobs WHERE id=?', (job,)).fetchone()
        if row:
            prefix = str(Path(row['path']).parent) + '/'
            for item in db.execute('SELECT path FROM files WHERE path>=? AND path<?', (prefix,prefix+'\uffff')).fetchall(): _track(db, Path(item['path']))
        db.execute('DELETE FROM jobs WHERE id=?', (job,))
        db.execute('DELETE FROM reservations WHERE job=?', (job,)); db.execute('DELETE FROM leases WHERE job=?', (job,))
        db.execute('DELETE FROM coverage WHERE job=?',(job,)); db.execute('DELETE FROM reference_coverage WHERE job=?',(job,))
        db.execute('DELETE FROM source_retries WHERE parent=? OR job=?',(job,job))
        db.execute("DELETE FROM outbox WHERE job=? OR (job IS NULL AND json_extract(request,'$.parent_job')=?)",(job,job))


def completed_keys(keys):
    found = set()
    with connection() as db:
        for offset in range(0, len(keys), 500):
            batch = keys[offset:offset + 500]
            if batch:
                found.update(row[0] for row in db.execute("SELECT request_key FROM jobs WHERE shared=1 AND state='complete' AND request_key IN (" + ','.join('?' for _ in batch) + ')', batch))
    return found


def entry_paths(owner=None, due=None, limit=None):
    clauses, args = [], []
    if owner: clauses.append('owner=?'); args.append(str(owner))
    order = 'updated'
    if due in ('watch', 'followup'):
        clauses += ['monitoring=1', f'{due}_due<=?']; args.append(time.time()); order = f'{due}_due'
    elif due == 'recheck':
        clauses += ["state='complete'", 'recheck_due<=?']; args.append(time.time()); order = 'recheck_due'
    sql = 'SELECT path FROM entries' + (' WHERE ' + ' AND '.join(clauses) if clauses else '') + f' ORDER BY {order}'
    if limit: sql += ' LIMIT ?'; args.append(limit)
    with connection() as db: return [Path(r[0]) for r in db.execute(sql, args)]


def transient_failure(before, limit):
    """The oldest shared search that failed on a temporary archive or queue problem
    ("Retry shortly") before `before`, with fewer than `limit` automatic retries."""
    with connection() as db:
        row = db.execute("SELECT path FROM entries WHERE shared=1 AND state='failed' AND completed<=? "
            "AND payload LIKE '%retry shortly%' AND COALESCE(json_extract(payload,'$.transient_retries'),0)<? "
            "AND COALESCE(json_extract(payload,'$.retry_after'),0)<=? ORDER BY completed LIMIT 1",
            (before, limit, time.time())).fetchone()
    return Path(row[0]) if row else None


def entry_page(owner, page=1, view='all', *, readonly=False):
    """SQL aggregate/filter before reading at most one page of evidence JSON."""
    # Reused legacy entries are hidden by deterministic evidence identity.
    with connection() as db:
        # The first materialized summary and subsequent entry/review deltas must
        # observe one state, otherwise a concurrent first poll can cache old counts.
        db.execute('BEGIN' if readonly else 'BEGIN IMMEDIATE')
        db.create_function('reused', 1, lambda value: __import__('uuid').uuid5(__import__('uuid').UUID(SHARED_OWNER), str(value)).__str__())
        cte = '''WITH visible AS (
            SELECT e.* FROM entries e WHERE (e.shared=1 OR e.owner=?)
            AND NOT(e.shared=0 AND EXISTS(SELECT 1 FROM entries x WHERE x.shared=1 AND x.job=reused(e.job)))
          ), assessed AS (
            SELECT s.path, e.tic, json_extract(e.payload,'$.signals[' || s.rank || '].period_days') AS period,
              COALESCE(r.disposition,s.base_review,'unreviewed') AS disposition, CASE COALESCE(r.disposition,s.base_review)
              WHEN 'follow-up' THEN 'shortlist' WHEN 'rejected' THEN 'screened' WHEN 'known' THEN 'reported'
              ELSE s.base_group END AS grp,
              CASE WHEN r.disposition='follow-up' THEN 1 WHEN r.disposition IN ('rejected','known') THEN 0
              ELSE s.monitoring END AS monitoring
            FROM signals s JOIN visible e ON e.path=s.path LEFT JOIN reviews r ON r.owner=? AND r.job=e.job AND r.key=s.key
          ) '''
        params = (str(owner), str(owner))
        saved = db.execute('SELECT payload FROM summaries WHERE owner=?',(str(owner),)).fetchone()
        if saved:
            metrics = json.loads(saved[0])
        else:
            summary = db.execute(cte + "SELECT COUNT(*) total,COALESCE(SUM(shared=1 AND state='complete'),0) screened,COALESCE(SUM(incomplete),0) incomplete FROM visible", params).fetchone()
            counts = dict.fromkeys(('shortlist','incomplete','screened','reported'),0)
            counts.update({r[0]:r[1] for r in db.execute(cte+'SELECT grp,COUNT(*) FROM assessed GROUP BY grp',params)})
            monitoring = db.execute(cte+'SELECT COALESCE(SUM(monitoring),0) FROM assessed',params).fetchone()[0]
            matching = {'all':summary['total']}
            for group in counts:
                matching[group] = db.execute(cte+'SELECT COUNT(DISTINCT path) FROM assessed WHERE grp=?',params+(group,)).fetchone()[0]
            matching['review'] = db.execute(cte+'SELECT COUNT(DISTINCT path) FROM assessed WHERE monitoring=1',params).fetchone()[0]
            metrics = dict(summary) | {'counts':counts,'monitoring_count':monitoring,'matching_by_view':matching}
            if not readonly:
                db.execute('INSERT OR REPLACE INTO summaries VALUES(?,?)',(str(owner),json.dumps(metrics)))
        where, extra = '', ()
        if view == 'pending':
            from .reported_signals import catalog_index, snapshot, unavailable
            index = catalog_index(snapshot())
            db.create_function('unreported', 2, lambda tic, period: bool(index.checked(tic) and not index.period_association(tic, period)))
            where = " WHERE EXISTS(SELECT 1 FROM assessed a WHERE a.path=visible.path AND a.grp='shortlist' AND a.disposition='unreviewed' AND unreported(a.tic,a.period))"
        elif view == 'review': where = ' WHERE EXISTS(SELECT 1 FROM assessed a WHERE a.path=visible.path AND a.monitoring=1)'
        elif view != 'all': where = ' WHERE EXISTS(SELECT 1 FROM assessed a WHERE a.path=visible.path AND a.grp=?)'; extra = (view,)
        matching = metrics['matching_by_view'].get(view,0)
        pending = {}
        if view == 'pending':
            # Filter before pagination: kept signals never hide later unreviewed work.
            matching = db.execute(cte+'SELECT COUNT(*) FROM visible'+where,params).fetchone()[0]
            pending['pending_count'] = db.execute(cte+"SELECT COUNT(*) FROM assessed WHERE grp='shortlist' AND disposition='unreviewed' AND unreported(tic,period)",params).fetchone()[0]
            pending['catalog_unavailable'] = unavailable(index)
            pending['catalog_pending'] = 0 if index.data.get('complete') else metrics['counts']['shortlist']
        paths = [Path(r[0]) for r in db.execute(cte + 'SELECT path FROM visible' + where + ' ORDER BY updated DESC,path LIMIT 30 OFFSET ?', params + extra + (max(0, page-1)*30,))]
        return {k:v for k,v in metrics.items() if k!='matching_by_view'} | {'matching':matching,'paths':paths} | pending


def sync_files(folder):
    folder = Path(folder)
    with connection() as db:
        db.execute('BEGIN IMMEDIATE')
        prefix = str(folder) + '/'
        known = {r[0] for r in db.execute('SELECT path FROM files WHERE path>=? AND path<?', (prefix,prefix+'\uffff'))}
        actual = {str(p) for p in folder.rglob('*') if p.is_file() and not p.is_symlink()}
        for path in known | actual: _track(db, Path(path))
        size = db.execute('SELECT COALESCE(SUM(size),0) FROM (SELECT DISTINCT device,inode,size FROM files WHERE path>=? AND path<?)', (prefix,prefix+'\uffff')).fetchone()[0]
        if folder.name:
            from .limits import JOB_BYTES
            db.execute('UPDATE reservations SET bytes=?,updated=? WHERE job=?', (max(0, JOB_BYTES-size),time.time(),folder.name))
        return size


def evidence_bytes():
    with connection() as db: return int(db.execute("SELECT value FROM meta WHERE key='evidence_bytes'").fetchone()[0])


def reserve(job, amount, capacity):
    from .limits import CapacityError
    with connection() as db:
        db.execute('BEGIN IMMEDIATE')
        used = int(db.execute("SELECT value FROM meta WHERE key='evidence_bytes'").fetchone()[0])
        reserved = db.execute('SELECT COALESCE(SUM(bytes),0) FROM reservations WHERE job<>?', (job,)).fetchone()[0]
        if used + reserved + amount > capacity: raise CapacityError('Discovery storage limit reached.')
        db.execute('INSERT OR REPLACE INTO reservations VALUES(?,?,?)', (job, amount,time.time()))


def reserved_bytes():
    with connection() as db: return db.execute('SELECT COALESCE(SUM(bytes),0) FROM reservations').fetchone()[0]


def release(job):
    with connection() as db:
        db.execute('DELETE FROM reservations WHERE job=?', (str(job),)); db.execute('DELETE FROM leases WHERE job=?', (str(job),))
        prefix='search-cache:'+str(job)+':'
        db.execute('DELETE FROM reservations WHERE job>=? AND job<?',(prefix,prefix+'\uffff'))


# Details rebuilds prefer paired computers. The server runs one itself once no
# helper has taken it for this long, or at once when no helper is connected, so
# investigations and the survey never stall on them.
LOCAL_GRACE_SECONDS = 900


def claim(worker, shared_enabled=True, remote=False, browser=False, exclude_contributor=None, local_grace=LOCAL_GRACE_SECONDS):
    # Weighted, persisted round robin: bounded service for every stage even under a
    # permanent backlog. FIFO within each stage. One lease per job across processes.
    # Spend every other turn on existing investigations (including their missing
    # light curves), with bounded progress for each other stage. Remote workers
    # still accept only public searches; prioritize investigation inputs there.
    stages = ('search',) if remote else ('investigate','followup','investigate','source','investigate','recheck',
                                       'investigate','render','investigate','pixels','investigate','search')
    with connection() as db:
        db.execute('BEGIN IMMEDIATE')
        now = time.time()
        db.execute('DELETE FROM leases WHERE expires<?', (now,))
        cursor = db.execute("SELECT value FROM meta WHERE key='queue_cursor'").fetchone()
        start = int(cursor[0]) if cursor else 0
        for offset in range(len(stages)):
            index = (start + offset) % len(stages)
            row = db.execute('''SELECT j.* FROM jobs j LEFT JOIN leases l ON l.job=j.id
              WHERE j.state='queued' AND (j.operation=? OR
                (?='investigate' AND j.operation='search' AND json_extract(j.payload,'$.investigation_dependency')=1))
              AND j.ready<=? AND l.job IS NULL
              AND ((j.shared=0 AND j.operation!='investigate') OR ?=1)
              AND (?=0 OR (j.shared=1 AND json_extract(j.payload,'$.survey')=1
                   AND (j.parent IS NULL OR json_extract(j.payload,'$.cache_rebuild_of') IS NOT NULL)
                   AND json_extract(j.payload,'$.investigation_id') IS NULL))
              AND (?=1 OR COALESCE(json_extract(j.payload,'$.local_only'),0)=0
                   OR json_extract(j.payload,'$.browser_proposal') IS NOT NULL
                   OR COALESCE(json_extract(j.payload,'$.browser_submitted_count'),0)>0
                   OR (json_extract(j.payload,'$.cache_rebuild_of') IS NOT NULL AND j.created<=?))
              AND (?=0 OR json_extract(j.payload,'$.browser_proposal') IS NULL)
              AND (?=0 OR ?=1 OR coalesce(json_extract(j.payload,'$.browser_submitted_count'),0)=0)
              AND (?=1 OR coalesce(json_extract(j.payload,'$.browser_replica_until'),0)<=?)
              AND (?=0 OR coalesce(json_extract(j.payload,'$.browser_unavailable'),0)=0)
              AND (? IS NULL OR NOT EXISTS (SELECT 1 FROM json_each(json_extract(j.payload,'$.contribution_peers')) WHERE value=?))
              ORDER BY (j.operation='investigate') DESC,
                COALESCE(json_extract(j.payload,'$.investigation_dependency'),0) DESC,
                (json_extract(j.payload,'$.cache_rebuild_of') IS NOT NULL) DESC,j.created LIMIT 1''', (stages[index],stages[index],now,int(shared_enabled),int(remote),int(remote),now-local_grace,int(remote),
                  int(remote),int(browser),int(remote),now,int(browser),exclude_contributor,exclude_contributor)).fetchone()
            if row:
                db.execute('INSERT INTO leases VALUES(?,?,?)', (row['id'],worker,now+120))
                if not remote:
                    db.execute("INSERT OR REPLACE INTO meta VALUES('queue_cursor',?)", (str((index+1)%len(stages)),))
                return dict(row) | {'data': json.loads(row['payload'])}
    return None


def heartbeat(job, worker):
    with connection() as db: db.execute('UPDATE leases SET expires=? WHERE job=? AND worker=?', (time.time()+120,job,worker))


def index_products(rows):
    from .archive import product_identity, valid_light_curve
    with connection() as db:
        for row in rows:
            if not valid_light_curve(row): continue
            db.execute('INSERT OR REPLACE INTO products VALUES(?,?,?,?,?,?)', (product_identity(row),str(int(row['target_name'])),int(row['sequence_number']),row.get('provenance_name',''),time.time(),json.dumps(row)))


def products_for(tic):
    with connection() as db: return [json.loads(r[0]) for r in db.execute('SELECT payload FROM products WHERE tic=? ORDER BY sector', (str(tic),))]


def stage_request(owner,request):
    key = request_key(request)
    with connection() as db:
        db.execute('INSERT OR IGNORE INTO outbox VALUES(?,?,?,?,NULL)',(key,str(owner),json.dumps(request),time.time()))
    return key


def stage_enqueued(key,job):
    with connection() as db: db.execute('UPDATE outbox SET job=? WHERE key=?',(str(job),key))


def pending_stages(limit=8):
    with connection() as db:
        return [dict(row) | {'data':json.loads(row['request'])} for row in db.execute('SELECT * FROM outbox WHERE job IS NULL ORDER BY created LIMIT ?',(limit,))]


def due_source_retries(limit=8):
    with connection() as db:
        return [dict(row) for row in db.execute('SELECT * FROM source_retries WHERE due<=? ORDER BY due LIMIT ?', (time.time(),limit))]


def defer_source_retry(parent, due):
    with connection() as db: db.execute('UPDATE source_retries SET due=? WHERE parent=?',(due,str(parent)))


def reconcile_storage():
    """Periodic recovery of non-JSON writes/deletions, outside admission requests."""
    base = _root()
    with connection() as db:
        db.execute('BEGIN IMMEDIATE')
        known = {row[0] for row in db.execute('SELECT path FROM files')}
        actual = {str(path) for name in ('jobs','shared','surveys','artifacts') for path in (base/name).rglob('*') if path.is_file() and not path.is_symlink()}
        for path in actual | known: _track(db,Path(path))


def defer_entry(path,kind,until):
    if kind not in ('watch','followup','recheck'): raise ValueError('Unknown retry kind')
    with connection() as db: db.execute(f'UPDATE entries SET {kind}_due=? WHERE path=?',(until,str(path)))


def prioritize_targets(targets):
    """Cheap auditable cohort ordering; retains every star and every fourth FIFO slot."""
    coverage, known, properties = {}, {}, {}
    with connection() as db:
        for start in range(0,len(targets),400):
            ids = [str(target['tic']) for target in targets[start:start+400]]
            if not ids: continue
            marks = ','.join('?' for _ in ids)
            coverage.update({r[0]:r[1] for r in db.execute(f'SELECT tic,COUNT(DISTINCT sector) FROM products WHERE tic IN ({marks}) GROUP BY tic',ids)})
            for row in db.execute(f'SELECT * FROM stars WHERE tic IN ({marks})',ids):
                known[row['tic']]=row['known_count']; properties[row['tic']]=json.loads(row['payload'])
    ranked=[]
    for index,target in enumerate(targets):
        tic=str(target['tic']); star=properties.get(tic,{})
        cached=_root()/'metadata'/'stars'/f'{tic}.json'
        if cached.exists():
            try:
                saved=json.loads(cached.read_text())
                if time.time()-saved.get('checked_at',0)<7*86400: star=saved.get('star',star)
            except (ValueError,OSError): pass
        reasons=['newest released sectors enumerated first']
        sectors=coverage.get(tic,1); score=2*min(max(0,sectors-1),7)
        if sectors>1: reasons.append(f'{sectors} indexed sectors available for combined search')
        radius=star.get('radius')
        if isinstance(radius,(int,float)) and 0<radius<=.8:
            score+=4; reasons.append('cached stellar radius at most 0.8 solar radii')
        if known.get(tic,0): score+=2; reasons.append('known-signal host retained for additional-planet search')
        row={**target,'cohort':{'policy':'yield-priority-1','priority_score':score,'indexed_sectors':sectors,'reasons':reasons}}
        ranked.append((score,index,row))
    ranked.sort(key=lambda item:(-item[0],item[1]))
    by_index={index:row for _,index,row in ranked}; output=[]
    while by_index:
        if len(output)%4==3:
            index=min(by_index)
        else:
            while ranked and ranked[0][1] not in by_index: ranked.pop(0)
            index=ranked.pop(0)[1]
        output.append(by_index.pop(index))
    return output


def _entry_metrics(db,path,owner):
    metrics={'total':0,'screened':0,'incomplete':0,'monitoring_count':0,
             'counts':dict.fromkeys(('shortlist','incomplete','screened','reported'),0),
             'matching_by_view':dict.fromkeys(('all','review','shortlist','incomplete','screened','reported'),0)}
    row=db.execute('SELECT * FROM entries WHERE path=?',(path,)).fetchone()
    if not row or (not row['shared'] and row['owner']!=owner): return metrics
    if not row['shared']:
        from uuid import UUID,uuid5
        reused=str(uuid5(UUID(SHARED_OWNER),str(row['job'])))
        if db.execute('SELECT 1 FROM entries WHERE shared=1 AND job=?',(reused,)).fetchone(): return metrics
    reviews={r[0]:r[1] for r in db.execute('SELECT key,disposition FROM reviews WHERE owner=? AND job=?',(owner,row['job']))} if row['shared'] else {}
    metrics.update(total=1,screened=int(row['shared'] and row['state']=='complete'),incomplete=row['incomplete'])
    metrics['matching_by_view']['all']=1
    for item in db.execute('SELECT * FROM signals WHERE path=?',(path,)):
        review=reviews.get(item['key'],item['base_review'])
        group={'follow-up':'shortlist','rejected':'screened','known':'reported'}.get(review,item['base_group'])
        monitored=1 if review=='follow-up' else 0 if review in ('known','rejected') else item['monitoring']
        metrics['counts'][group]+=1; metrics['matching_by_view'][group]=1
        metrics['monitoring_count']+=monitored
        if monitored: metrics['matching_by_view']['review']=1
    return metrics


def _cached_before(db,path,owner,shared):
    if shared: owners=[r[0] for r in db.execute('SELECT owner FROM summaries')]
    else: owners=[r[0] for r in db.execute('SELECT owner FROM summaries WHERE owner=?',(owner,))]
    return {viewer:_entry_metrics(db,path,viewer) for viewer in owners}


def _cached_after(db,path,before):
    for owner,previous in before.items():
        row=db.execute('SELECT payload FROM summaries WHERE owner=?',(owner,)).fetchone()
        if not row: continue
        summary=json.loads(row[0]); current=_entry_metrics(db,path,owner)
        for field in ('total','screened','incomplete','monitoring_count'): summary[field]+=current[field]-previous[field]
        for field in ('counts','matching_by_view'):
            for key in summary[field]: summary[field][key]+=current[field][key]-previous[field][key]
        db.execute('UPDATE summaries SET payload=? WHERE owner=?',(json.dumps(summary),owner))


def science_configuration(request):
    keys=('source','period_min','period_max','trend_days','mask_known','search_mode','combined_search','max_signals')
    config={key:request.get(key) for key in keys}
    if request.get('extended_search'):
        config['extended_search']=True
    config['science_version']=request.get('science_version',SCIENCE_VERSION)
    return hashlib.sha256(json.dumps(config,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def _index_coverage(db,job,result):
    from .archive import product_identity
    # Exact executed archive rows are required. A TIC/sector or output URI alone
    # cannot prove the input version/cadence, so legacy results remain explicit.
    products=result.get('selected_products',[])
    if not products or not result.get('tic'): return
    reference_sectors = set(result.get('reference_covered_sectors',job.get('reference_sectors',job.get('sectors',[]))))
    searched_sectors = reference_sectors | set(result.get('enhanced_covered_sectors',[]))
    # Selected/downloaded inputs may include deliberately omitted sectors or a
    # failed enhanced lane. Only actual successful-lane coverage can deduplicate.
    products = [row for row in products if int(row.get('sequence_number',0)) in searched_sectors]
    db.execute('DELETE FROM coverage WHERE job=? AND tic=?',(job['id'],str(result['tic'])))
    db.executemany('INSERT INTO coverage VALUES(?,?,?,?)',[(job['id'],str(result['tic']),science_configuration(job),identity) for identity in {product_identity(row) for row in products}])
    db.execute('DELETE FROM reference_coverage WHERE job=? AND tic=?',(job['id'],str(result['tic'])))
    db.executemany('INSERT INTO reference_coverage VALUES(?,?,?)',[(job['id'],str(result['tic']),int(sector)) for sector in set(reference_sectors)])


def covered_requests(requests):
    from .archive import product_identity
    covered=set()
    with connection() as db:
        for request in requests:
            products={product_identity(row) for row in request.get('products',[])}
            if not products or len(request.get('targets',[]))!=1: continue
            marks=','.join('?' for _ in products)
            scope, owner = ('j.shared=1',None) if request.get('shared') else ('j.owner=?',request.get('owner'))
            if owner is None and not request.get('shared'): continue
            args=(str(request['targets'][0]),science_configuration(request),*products)
            if owner is not None: args += (str(owner),)
            rows=db.execute(f"SELECT c.job FROM coverage c JOIN jobs j ON j.id=c.job WHERE j.state='complete' AND c.tic=? AND c.config=? AND c.product IN ({marks}) AND {scope} GROUP BY c.job HAVING COUNT(DISTINCT c.product)=?",
                args+(len(products),)).fetchall()
            for row in rows:
                references={r[0] for r in db.execute('SELECT sector FROM reference_coverage WHERE job=? AND tic=?',(row['job'],str(request['targets'][0])))}
                if set(request.get('reference_sectors',request.get('sectors',[]))) <= references:
                    covered.add(request_key(request)); break
    return covered


def preferred_manifest_targets(targets):
    """Resolve cross-pipeline duplicates once per manifest page, before enqueue."""
    from .archive import select_manifest_products
    groups={}
    with connection() as db:
        for start in range(0,len(targets),400):
            batch=targets[start:start+400]
            if not batch: continue
            ids=[str(target['tic']) for target in batch]
            sectors=sorted({target['sector'] for target in batch})
            marks=','.join('?' for _ in ids); smarks=','.join('?' for _ in sectors)
            for row in db.execute(f'SELECT tic,sector,payload FROM products WHERE tic IN ({marks}) AND sector IN ({smarks})',(*ids,*sectors)):
                groups.setdefault((row['tic'],row['sector']),[]).append(json.loads(row['payload']))
    return [{**target,'products':select_manifest_products(groups.get((str(target['tic']),target['sector']),target.get('products',[])),target['tic'],[target['sector']])} for target in targets]


def job_paths():
    with connection() as db: return [Path(row[0]) for row in db.execute('SELECT path FROM jobs ORDER BY created')]
