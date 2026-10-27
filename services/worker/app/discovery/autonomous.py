"""Bounded automatic Second Look admissions into the existing investigation queue.

Selection is deterministic, signal-specific and recoverable from investigation
records. Scores only order work; they are not probabilities or scientific verdicts.
"""
from __future__ import annotations

import hashlib
import json
import math
import time

from .archive import atomic_json, root
from .manager import ACTIVE, SHARED_OWNER

VERSION = 'second-look-autonomy-1'
DAILY_ADMISSIONS = 4
PENDING_LIMIT = 2
CHECK_SECONDS = 60
REFRESH_SECONDS = 86400


def selection(items, records, now):
    """Choose without reading flux, labels, inspection decisions or hidden truth."""
    admitted = [r for r in records if r.get('selection', {}).get('policy') == VERSION]
    if sum(r['created_at'] > now - 86400 for r in admitted) >= DAILY_ADMISSIONS:
        return None
    # A completed case in a catalog-outage backoff has useful saved evidence;
    # it must not occupy every admission slot while unrelated stars can advance.
    if sum(r['state'] in ACTIVE and (bool(r.get('job_id')) or r.get('retry_at', 0) <= now) for r in admitted) >= PENDING_LIMIT:
        return None
    seen = {r['selection']['signal_id'] for r in admitted}
    # Manual investigations of this exact signal also prevent duplicate work.
    seeds = {(r.get('catalog_candidate', {}).get('provenance', {}).get('run'),
              r.get('catalog_candidate', {}).get('provenance', {}).get('tceid')) for r in records}
    available = []
    for item in items:
        if item['id'] in seen or (item['run'], item['tceid']) in seeds:
            continue
        if 'eb-catalog' in item['tags']:
            continue  # Already categorized: a catalogued eclipsing binary at this period.
        values = [item.get(k) for k in ('period_days', 'epoch_btjd', 'duration_hours', 'depth_ppm', 'mes')]
        if any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
            continue
        if not (item['period_days'] > 0 and 0 < item['duration_hours'] < 24 * item['period_days']
                and 0 < item['depth_ppm'] < 1e6 and item['mes'] >= 7.1):
            continue
        available.append(item)
    if not available:
        return None
    unusual = [i for i in available if i['category'] >= 2]
    explore = (len(admitted) + 1) % 4 == 0 and bool(unusual)
    if explore:
        # Hash order rotates between batches, without letting MES dominate the
        # sparse, binary-host or otherwise unusual exploration population.
        salt = str(len(admitted) // 4)
        chosen = min(unusual, key=lambda i: hashlib.sha256((salt + ':' + i['id']).encode()).hexdigest())
    else:
        chosen = min(available, key=lambda i: (i['category'], -i['mes'], i['id']))
    return chosen, {'policy': VERSION, 'signal_id': chosen['id'], 'lane': 'exploration' if explore else 'priority',
                    'admitted_at': now, 'tags': chosen['tags'], 'mes': chosen['mes'],
                    'reason': 'Bounded exploration of flagged signals' if explore else 'Published triage category, then MES',
                    'discovery_claim': False}


def maintain(manager):
    from . import second_look as sl
    from .investigations import create_seeded, visible
    from .survey import enabled
    now = time.time()
    if manager.stopping.is_set() or not enabled() or getattr(manager, 'blocked_by_observations', False):
        return False
    if now < getattr(manager, '_autonomous_check_at', 0):
        return False
    manager._autonomous_check_at = now + CHECK_SECONDS
    current = sl.state()
    if (current.get('triage_version') != sl.TRIAGE_VERSION or now - current.get('loaded_at', 0) >= REFRESH_SECONDS):
        try:
            sl.refresh()  # Dedicated bounded network thread; no supervisor lock.
        except ValueError:
            pass  # Respect the shared archive's own retry/backoff.
    if not (sl.folder() / 'signals.sqlite3').exists():
        return False
    # Never admit from an obsolete policy while its replacement is loading.
    if current.get('triage_version') != sl.TRIAGE_VERSION:
        return False
    monitor(manager, now)
    with manager.lock:
        records = visible(SHARED_OWNER)
        with sl._signals() as db:
            items = [sl.public_signal(row) for row in db.execute(
                f"select {sl.COLUMNS} from signals where status='rejected' order by category,mes desc,id")]
        proposal = selection(items, records, now)
        if not proposal:
            return False
        item, provenance = proposal
        _, raw = sl.get(SHARED_OWNER, item['id'])
        candidate = sl.seed(item, raw)
        if candidate['missing']:
            return False
        record = create_seeded(manager, SHARED_OWNER, candidate, automatic=True, selection=provenance)
        atomic_json(root() / 'autonomous.json', {'policy': VERSION, 'updated_at': now,
            'last_investigation': record['id'], 'last_signal': item['id'], 'last_lane': provenance['lane'],
            'daily_admissions': DAILY_ADMISSIONS, 'pending_limit': PENDING_LIMIT,
            'message': 'Selected automatically; existing investigation stages own execution and evidence.'})
        return True


def monitor(manager, now):
    """Probe one completed seeded signal per minute; unchanged inputs do no work.

    Archive catalogs are revisited weekly even after bounded outage retries are
    exhausted. A changed light-curve product manifest triggers fresh preparation.
    All mutations remain ordinary investigation JSON, with no schema migration.
    """
    from .archive import ArchiveError, host_products, recent_products
    from .catalog_candidates import TCE_SECTORS
    from .investigations import folder
    from . import second_look as sl
    due = []
    with manager.lock:
        for path in folder(SHARED_OWNER).glob('*.json'):
            record = json.loads(path.read_text())
            if (record.get('source_type') == 'catalog' and record.get('automatic') and not record.get('deleting')
                    and record['state'] not in ACTIVE and record['state'] != 'reported'
                    and record.get('monitor', {}).get('next_check', 0) <= now and record.get('history')):
                due.append((record.get('monitor', {}).get('next_check', 0), path, record))
    if not due:
        return
    _, path, record = min(due, key=lambda r: (r[0], str(r[1])))
    try:
        products = recent_products(host_products(record['tic']), TCE_SECTORS)
        manifest = [{'sector': p['sequence_number'], 'uri': p['dataURL']} for p in products]
        digest = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    except (ArchiveError, ValueError, OSError):
        with manager.lock:
            current = json.loads(path.read_text())
            current['monitor'] = {**current.get('monitor', {}), 'next_check': now + 3600,
                                  'last_status': 'archive_unavailable'}
            atomic_json(path, current)
        return
    with manager.lock:
        current = json.loads(path.read_text())
        if current['state'] in ACTIVE or current.get('deleting'):
            return
        previous = current.get('monitor', {})
        changed_seed = None
        try:
            item, raw = sl.get(SHARED_OWNER, current['selection']['signal_id'])
            updated = sl.seed(item, raw)
            old_row = current['catalog_candidate']['provenance'].get('row_sha256')
            if not updated['missing'] and updated['provenance'].get('row_sha256') != old_row:
                changed_seed = updated
        except (FileNotFoundError, KeyError, ValueError):
            pass  # An absent TCE index is not evidence against the saved signal.
        from .compression import result_bytes
        folder = manager.directory(SHARED_OWNER, current['history'][-1]['job_id'], restore=False)
        try:
            result = json.loads(result_bytes(folder, f"result-{current['tic']}.json"))
        except FileNotFoundError:
            result = {}
        measured = {p.get('uri') for p in result.get('products', [])}
        changed = (bool(products) and (previous.get('manifest_sha256') != digest if previous.get('manifest_sha256')
                    else any(p['dataURL'] not in measured for p in products)))
        refresh = now - previous.get('catalog_checked_at', current['updated_at']) >= 7 * 86400
        current['monitor'] = {'manifest_sha256': digest, 'next_check': now + 86400,
                              'catalog_checked_at': now if refresh else previous.get('catalog_checked_at', current['updated_at']),
                              'last_status': 'changed' if changed else 'unchanged'}
        if changed_seed:
            from .catalog_candidates import canonical_bytes
            current.update(catalog_candidate=changed_seed, source_hash=hashlib.sha256(canonical_bytes(changed_seed)).hexdigest(),
                           source_created_at=now)
        if changed or refresh or changed_seed:
            current.update(state='queued', job_id=None, attempts=0, retry_at=0, updated_at=now,
                           refresh_catalogs=True, refresh_inputs=bool(changed or changed_seed),
                           message='New archive products or ephemeris available' if changed or changed_seed else 'Refreshing external evidence')
        atomic_json(path, current)
