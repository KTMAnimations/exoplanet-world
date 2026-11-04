"""Platform allocation and independent reviews, backed by durable file transactions.

The registry contains public-image evidence and attributed contributions only.
Account workspaces remain private. No scientific acceptance or submission follows
from review agreement, and a device result is still not independently replicated.
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
import fcntl
import os
from pathlib import Path
import shutil
import threading
import time
from uuid import uuid4

from .archive import ArchiveError
from .survey import duplicate
from ..rubin.storage import atomic_json, digest, file_hash, now, read_json

LEASE_SECONDS = 20 * 60
REVIEWERS = 2


def field_key(search):
    from .device import source_hashes
    return digest([{'date': search['date'], 'ra': round(float(search['ra']) % 360, 7),
                    'dec': round(float(search['dec']), 7), 'start_utc': search.get('start_utc'),
                    'width_arcmin': search.get('width_arcmin', 6)}, source_hashes()])[:32]


class SharedQueue:
    def __init__(self, manager):
        self.manager = manager
        self.root = manager.root / '_shared'
        self.mutex = threading.RLock()
        self.local = threading.local()

    @contextmanager
    def transaction(self):
        # The OS lock also fences multiple API processes and restarts. Nested
        # helpers share one transaction; no second flock on the same thread.
        with self.mutex:
            if getattr(self.local, 'state', None) is not None:
                yield self.local.state
                return
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            with (self.root / '.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                state = read_json(self.root / 'registry.json', {'version': 1, 'fields': {}, 'candidates': {}, 'inventory': None})
                self.local.state = state
                try:
                    yield state
                    atomic_json(self.root / 'registry.json', state)
                finally:
                    self.local.state = None

    def identity(self, path):
        return str(path.relative_to(self.manager.root))

    @staticmethod
    def alive(lease):
        return bool(lease and lease.get('expires', 0) > time.time())

    def lease(self, path):
        return {'holder': self.identity(path), 'owner': path.parent.name, 'token': uuid4().hex,
                'expires': time.time() + LEASE_SECONDS}

    def bootstrap(self):
        """Index existing evidence without changing or deleting account records."""
        with self.transaction() as state:
            if state.get('imported'): return
            from .device import source_hashes
            for job_file in sorted(self.manager.root.glob('*/*/job.json')):
                path = job_file.parent
                job = read_json(job_file)
                if not job.get('survey'): continue
                inventory = read_json(path / 'search-plan.json')
                if inventory:
                    if not state['inventory']: state['inventory'] = copy.deepcopy(inventory)
                    for search in inventory['fields']: self._field(state, search)
                for result_file in sorted((path / 'fields').glob('*/result.json')):
                    result = read_json(result_file)
                    search = result.get('search')
                    if not search and inventory:
                        index = int(result_file.parent.name)
                        if index < len(inventory['fields']): search = inventory['fields'][index]
                    if not search: continue
                    # Reuse completed analyses only with the current science code.
                    if result.get('implementation_sha256') == source_hashes():
                        entry = self._field(state, search)
                        if not entry.get('complete'):
                            try: self._retain_result(path, search, result)
                            except (OSError, ArchiveError):
                                entry['import_warning'] = 'Original source evidence is unavailable; completed analysis was not reused'
                                continue
                            entry.update(complete=True, source=self.identity(path), completed_at=now())
                result = read_json(path / 'result.json', {})
                reviews = read_json(path / 'reviews.json', {})
                for track in result.get('tracks', []):
                    if track.get('catalog_status') != 'unmatched': continue
                    candidate = self._candidate(state, path, track, path / track['id'])
                    if not candidate: continue
                    review = reviews.get(track['id'])
                    if review:
                        candidate['reviews'][path.parent.name] = copy.deepcopy(review)
                    elif not candidate['assignments']:
                        candidate['assignments'][path.parent.name] = {**self.lease(path), 'role': 'first'}
                    followup = read_json(path / track['id'] / 'followup.json')
                    if followup and review and review['decision'] == 'keep' and not candidate.get('followup'):
                        candidate['followup'] = copy.deepcopy(followup)
            state['imported'] = True

    def _field(self, state, search):
        key = field_key(search)
        return state['fields'].setdefault(key, {'search': copy.deepcopy(search), 'attempts': 0, 'viewed_by': []})

    def _retain_result(self, path, search, result, folder=None, *, sources=True):
        folder = folder or self.root / 'fields' / field_key(search)
        retained = copy.deepcopy(result)
        for item in retained.get('source_files', []):
            if not sources:
                # Public archive bytes stay re-fetchable by URL and checksum;
                # automatic fields without reviewable tracks keep receipts only.
                item.update(stored_path=None, retained=False)
                continue
            source = path / item['stored_path']
            if not source.resolve().is_relative_to(path.resolve()) or source.is_symlink() or file_hash(source) != item['stored_sha256']:
                raise ArchiveError('Shared source evidence failed its checksum')
            target = folder / 'sources' / (item['stored_sha256'] + '.fits.gz')
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                try: os.link(source, target)
                except OSError: shutil.copyfile(source, target)
            if file_hash(target) != item['stored_sha256']: raise ArchiveError('Shared source evidence failed its checksum')
            item['stored_path'] = str(target.relative_to(self.root))
        atomic_json(folder / 'result.json', retained)

    def _candidate(self, state, path, track, images):
        if len(track.get('observations', [])) < 4: return None
        # Identity uses shared exposure IDs and measured positions, not local
        # detector IDs, so overlapping cutouts converge on the same candidate.
        existing = next((c for c in state['candidates'].values() if duplicate(track, c['track'])), None)
        if existing:
            origin = {'job': self.identity(path), 'track': track['id']}
            if origin not in existing['origins']: existing['origins'].append(origin)
            return existing
        info = read_json(images / 'images.json', {})
        if info.get('state') != 'ready' or len(info.get('frames', [])) != len(track['observations']): return None
        frames = [images / f'frame-{i}.png' for i in range(len(info['frames']))]
        if not all(p.is_file() and not p.is_symlink() for p in frames): return None
        key = digest(sorted((o['exposure'], round(o['ra'], 7), round(o['dec'], 7)) for o in track['observations']))[:20]
        folder = self.root / 'candidates' / key
        folder.mkdir(parents=True, exist_ok=True)
        checksums = []
        for image in frames:
            shutil.copyfile(image, folder / image.name)
            checksums.append(file_hash(folder / image.name))
        atomic_json(folder / 'images.json', info)
        clean = {k: v for k, v in track.items() if k not in {'review', 'followup', 'shared_review', 'shared_id'}}
        candidate = {'id': key, 'track': clean, 'images': info, 'frame_sha256': checksums,
                     'created_at': now(), 'origins': [{'job': self.identity(path), 'track': track['id']}],
                     'reviews': {}, 'assignments': {}}
        state['candidates'][key] = candidate
        return candidate

    def candidate(self, state, path, track):
        origin = {'job': self.identity(path), 'track': track}
        return next((c for c in state['candidates'].values() if origin in c['origins']), None)

    def publish(self, path, work, result, directory):
        from .autonomous import retains_sources
        automatic = bool(read_json(path / 'job.json', {}).get('autonomous'))
        with self.transaction() as state:
            entry = self._field(state, work['search'])
            self._retain_result(path, work['search'], result, sources=not automatic or retains_sources(result))
            entry.update(complete=True, source=self.identity(path), completed_at=now(), lease=None)
            if automatic: entry['automatic'] = True
            tracks = []
            for track in result['tracks']:
                if track['catalog_status'] != 'unmatched': continue
                candidate = self._candidate(state, path, track, directory / track['id'])
                if not candidate: continue
                if automatic:
                    # A computer is not a reviewer: both review slots stay open.
                    tracks.append({**track, 'shared_id': candidate['id']})
                    continue
                owner = path.parent.name
                occupied = self._occupied(candidate)
                if owner not in candidate['reviews'] and owner not in occupied and len(occupied) >= REVIEWERS:
                    continue
                if owner not in candidate['reviews']:
                    candidate['assignments'][owner] = {**self.lease(path), 'role': 'independent' if occupied else 'first'}
                tracks.append({**track, 'shared_id': candidate['id']})
            return tracks

    def _occupied(self, candidate):
        return set(o for o, r in candidate['reviews'].items() if r['decision'] != 'unreviewed') | set(
            o for o, lease in candidate['assignments'].items() if self.alive(lease))

    def _assign_review(self, state, path, exclude=(), *, finish=True):
        owner = path.parent.name
        for candidate in state['candidates'].values():
            if candidate['id'] in exclude: continue
            # Prior labels stay hidden until this reviewer has made a decision.
            occupied = self._occupied(candidate)
            if owner in candidate['reviews'] and candidate['reviews'][owner]['decision'] != 'unreviewed': continue
            assignment = candidate['assignments'].get(owner)
            if self.alive(assignment) and assignment['holder'] != self.identity(path): continue
            if owner not in occupied and len(occupied) >= REVIEWERS: continue
            candidate['assignments'][owner] = {**self.lease(path), 'role': 'independent' if occupied - {owner} else 'first'}
            folder = self.root / 'candidates' / candidate['id']
            # Reuse immutable saved thumbnails, never launch detection here.
            track = {**candidate['track'], 'id': candidate['id'], 'shared_id': candidate['id']}
            target = path / track['id']; target.mkdir(parents=True, exist_ok=True)
            for i, checksum in enumerate(candidate['frame_sha256']):
                source = folder / f'frame-{i}.png'
                if file_hash(source) != checksum: raise ArchiveError('Saved candidate image failed its checksum')
                shutil.copyfile(source, target / source.name)
            atomic_json(target / 'images.json', candidate['images'])
            origin = {'job': self.identity(path), 'track': track['id']}
            if origin not in candidate['origins']: candidate['origins'].append(origin)
            result = read_json(path / 'result.json') or {'tracks': [], 'fields': [], 'detections': 0,
                'source': {}, 'coordinate_frame': 'ICRS', 'time_scale': 'UTC', 'observatory': {'mpc_code': 'W84'},
                'scope': 'Shared device-computed evidence; independent human review is not independent pixel replication.'}
            if not any(t['id'] == track['id'] for t in result['tracks']): result['tracks'].append(track)
            atomic_json(path / 'result.json', result)
            self.manager._update(path, shared=True, **({'state': 'ready', 'message': 'Candidate ready for independent review'} if finish else {}))
            return True
        return False

    def refill_reviews(self, path):
        """Keep automatic Next supplied from saved images; never start pixel work."""
        with self.transaction() as state:
            result = read_json(path / 'result.json', {})
            existing = {c['id'] for c in state['candidates'].values()
                        if any(o['job'] == self.identity(path) for o in c['origins'])}
            reviews = read_json(path / 'reviews.json', {})
            waiting = sum(reviews.get(t['id'], {}).get('decision', 'unreviewed') == 'unreviewed'
                          for t in result.get('tracks', []))
            for _ in range(max(0, 3 - waiting)):
                if not self._assign_review(state, path, existing, finish=False): break
                existing = {c['id'] for c in state['candidates'].values()
                            if any(o['job'] == self.identity(path) for o in c['origins'])}

    def cached_packet(self, search):
        with self.transaction() as state:
            entry=state['fields'].get(field_key(search),{})
            source=entry.get('source') if entry.get('complete') else None
        if not source:return None
        origin=(self.manager.root/source).resolve()
        if not origin.is_relative_to(self.manager.root.resolve()):return None
        for file in sorted((origin/'device').glob('*/packet.json'),reverse=True):
            value=read_json(file)
            if value['target']['kind']=='survey' and field_key(value['search'])==field_key(search):return value
        return None

    def cached_source(self, search, url):
        result=read_json(self.root/'fields'/field_key(search)/'result.json',{})
        for record in result.get('source_files',[]):
            if record['archive_url']!=url or not record.get('stored_path'):continue
            source=self.root/record['stored_path']
            if source.resolve().is_relative_to(self.root.resolve()) and not source.is_symlink() and source.is_file() and file_hash(source)==record['stored_sha256']:
                return source,record
        return None

    def allocate(self, path, check, *, reviews=True, visual=False, refill=True):
        self.bootstrap()
        # Make saved independent reviews available alongside contributed compute,
        # without letting an unclassified candidate replace the next field.
        # Automatic contributors never hold review assignments.
        if not reviews and refill: self.refill_reviews(path)
        # Archive planning has its own lock, so slow archive I/O never blocks
        # classification, heartbeat or result transactions.
        with (self.root / '.planning.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for attempt in range(2):
                with self.transaction() as state:
                    self._recover_commits(state)
                    if reviews and self._assign_review(state, path): return None
                    available = [(key, f) for key, f in state['fields'].items() if (visual or not f.get('complete'))
                        and not f.get('unusable') and not self.alive(f.get('lease')) and f.get('retry_after', 0) <= time.time()
                        and path.parent.name not in f.get('viewed_by', [])]
                    available.sort(key=lambda item: (0 if visual and item[1].get('complete') else 1,item[1]['attempts']))
                    if available:
                        key, entry = available[0]
                        lease = self.lease(path); entry.update(lease=lease, attempts=entry['attempts'] + 1)
                        claim = {'key': key, 'token': lease['token']}
                        self.manager._update(path, shared=True, shared_claim=claim)
                        return entry['search'], claim
                    before = (state['inventory'] or {}).get('inventory_cursor')
                    has_inventory = state['inventory'] is not None
                if attempt: break
                from .survey import plan
                inventory = plan(self.root / 'planning', check, before=before)
                with self.transaction() as state:
                    for search in inventory['fields']: self._field(state, search)
                    state['inventory'] = inventory
                if has_inventory and before == inventory.get('inventory_cursor'): break
        raise ArchiveError('All available fields are reserved or completed. Try again shortly.')

    def adopt(self, path, work):
        """Fence packets prepared by a tab from before the shared-queue release."""
        self.bootstrap()
        with self.transaction() as state:
            entry = self._field(state, work['search'])
            lease = entry.get('lease')
            if entry.get('complete') or (self.alive(lease) and lease['holder'] != self.identity(path)):
                raise ArchiveError('This field is already assigned or completed. Load the next field.')
            if not self.alive(lease): entry['lease'] = self.lease(path)
            claim = {'key': field_key(work['search']), 'token': entry['lease']['token']}
            self.manager._update(path, shared=True, shared_claim=claim)
            return claim

    def _recover_commits(self, state):
        for entry in list(state['fields'].values()):
            lease = entry.get('lease')
            if entry.get('complete') or not lease: continue
            path = self.manager.root / lease['holder']
            work = read_json(path / 'device-work.json', {})
            if work.get('target', {}).get('kind') != 'survey' or not work.get('committed'): continue
            if work.get('shared_claim', {}).get('token') != lease['token']: continue
            directory = path / 'fields' / f"{work['target']['index']:04d}"
            result = read_json(directory / 'result.json')
            if result and result.get('device_packet_sha256') == work['sha256']:
                self.publish(path, work, result, directory)

    def validate(self, path, claim):
        with self.transaction() as state:
            lease = state['fields'].get(claim['key'], {}).get('lease')
            if not self.alive(lease) or lease['holder'] != self.identity(path) or lease['token'] != claim['token']:
                raise ArchiveError('This field reservation expired. Load another field.')
            return lease

    def release(self, path, *, viewed=False, failed=False, retry_seconds=3600, reporter=None):
        with self.transaction() as state:
            claim = read_json(path / 'job.json', {}).get('shared_claim')
            if claim:
                entry = state['fields'].get(claim['key'], {})
                lease = entry.get('lease')
                if lease and lease['holder'] == self.identity(path) and lease['token'] == claim['token']:
                    entry['lease'] = None
                    if viewed and path.parent.name not in entry['viewed_by']: entry['viewed_by'].append(path.parent.name)
                    if failed: entry['retry_after'] = time.time() + retry_seconds
                    if failed and reporter:
                        # Two separate contributors reproducing a pixel-gate
                        # failure retire the field for this science version.
                        reporters = entry.setdefault('field_failures', [])
                        if reporter not in reporters: reporters.append(reporter)
                        if len(reporters) >= 2: entry['unusable'] = True
                    work = read_json(path / 'device-work.json', {})
                    if work.get('shared_claim') == claim and not work.get('committed'):
                        atomic_json(path / 'device-work.json', {**work, 'superseded': True})
            for c in state['candidates'].values():
                lease = c.get('followup_lease')
                if not failed and lease and lease['holder'] == self.identity(path):
                    c['followup_lease'] = None
                    if c.get('followup') and c['followup']['state'] != 'ready': c['followup']['state'] = 'pending'
                    work = read_json(path / 'device-work.json', {})
                    if work.get('target', {}).get('kind') == 'followup' and not work.get('committed'):
                        atomic_json(path / 'device-work.json', {**work, 'superseded': True})

    def heartbeat(self, path):
        with self.transaction() as state:
            record = read_json(path / 'job.json', {})
            work = read_json(path / 'device-work.json', {})
            if record.get('shared_claim') and work and not work.get('committed') and not work.get('superseded') and work['target']['kind'] == 'survey':
                lease = self.validate(path, record['shared_claim']); lease['expires'] = time.time() + LEASE_SECONDS
            for c in state['candidates'].values():
                lease = c['assignments'].get(path.parent.name)
                if lease and lease['holder'] == self.identity(path) and self.alive(lease): lease['expires'] = time.time() + LEASE_SECONDS
                lease = c.get('followup_lease')
                if lease and lease['holder'] == self.identity(path) and self.alive(lease): lease['expires'] = time.time() + LEASE_SECONDS

    def review(self, path, track, review):
        with self.transaction() as state:
            c = self.candidate(state, path, track)
            if not c: return  # Historical non-survey experiments stay private.
            owner = path.parent.name
            previous = c['reviews'].get(owner)
            lease = c['assignments'].get(owner)
            retained_vote = previous and previous['decision'] != 'unreviewed'
            if not retained_vote and (not self.alive(lease) or lease['holder'] != self.identity(path)):
                if self.alive(lease) or len(self._occupied(c) - {owner}) >= REVIEWERS:
                    raise ArchiveError('This candidate is already assigned or reviewed by other observers.')
                # Saved findings remain reviewable after returning from an idle
                # session, provided another independent review slot is available.
                c['assignments'][owner] = {**self.lease(path), 'role': 'independent' if self._occupied(c) - {owner} else 'first'}
            if any(o != owner and r.get('observer_code') == review['observer_code'] and r['decision'] != 'unreviewed'
                   for o, r in c['reviews'].items()):
                raise ArchiveError('This observer code has already reviewed this candidate')
            c['reviews'][owner] = copy.deepcopy(review)
            c['assignments'].pop(owner, None)
            if review['decision'] == 'unreviewed':
                c['assignments'][owner] = {**self.lease(path), 'role': 'independent' if self._occupied(c) - {owner} else 'first'}
            if review['decision'] != 'keep' and (c.get('followup_lease') or {}).get('holder') == self.identity(path):
                c['followup_lease'] = None

    def decorate(self, path, tracks):
        state = read_json(self.root / 'registry.json', {})
        if not state: return tracks
        output = []
        for track in tracks:
            c = self.candidate(state, path, track['id'])
            if not c: output.append(track); continue
            own = c['reviews'].get(path.parent.name)
            lease = c['assignments'].get(path.parent.name)
            available = bool(own and own['decision'] != 'unreviewed') or (self.alive(lease) and lease['holder'] == self.identity(path)) or (not self.alive(lease) and len(self._occupied(c) - {path.parent.name}) < REVIEWERS)
            votes = [r for r in c['reviews'].values() if r['decision'] != 'unreviewed']
            status = 'awaiting_review'
            if len(votes) >= REVIEWERS:
                status = 'needs_review' if any(r['decision'] == 'unsure' for r in votes) else 'agreement' if len({r['decision'] for r in votes}) == 1 else 'disagreement'
            summary = {'role': (lease or {}).get('role', 'first'), 'state': status if own and own['decision'] != 'unreviewed' else 'awaiting_review', 'available': available}
            if own and own['decision'] != 'unreviewed':
                summary['reviews'] = [{k: r[k] for k in ('observer_code', 'decision', 'updated_at') if k in r} for r in votes]
            track = {**track, 'shared_id': c['id'], 'shared_review': summary}
            if own: track['review'] = own
            if c.get('followup') and own and own['decision'] == 'keep':
                followup = copy.deepcopy(c['followup'])
                lease = c.get('followup_lease')
                if self.alive(lease) and lease['holder'] != self.identity(path) and followup['state'] != 'ready':
                    followup.update(state='shared', message='Additional-night search is running on another device')
                track['followup'] = followup
            output.append(track)
        return output

    def followup(self, path, track):
        with self.transaction() as state:
            c = self.candidate(state, path, track)
            if not c: return True
            filename = path / track / 'followup.json'
            local = read_json(filename)
            lease = c.get('followup_lease')
            if lease:
                source = self.manager.root / lease['holder']
                work = read_json(source / 'device-work.json', {})
                source_track = work.get('target', {}).get('track')
                saved_progress = read_json(source / str(source_track) / 'followup.json', {})
                if work.get('committed') and work.get('shared_followup') == lease['token'] and saved_progress.get('cursor', 0) > (c.get('followup') or {}).get('cursor', 0):
                    c['followup'] = saved_progress
            saved = c.get('followup')
            if saved and saved['state'] == 'ready':
                atomic_json(filename, saved); return False
            lease = c.get('followup_lease')
            if self.alive(lease) and lease['holder'] != self.identity(path): return False
            if not self.alive(lease): c['followup_lease'] = self.lease(path)
            if saved: atomic_json(filename, {**saved, 'state': 'pending'})
            elif local: c['followup'] = local
            return True

    def publish_followup(self, path, track):
        with self.transaction() as state:
            c = self.candidate(state, path, track)
            if not c: return
            lease = c.get('followup_lease')
            if not self.alive(lease) or lease['holder'] != self.identity(path):
                raise ArchiveError('This additional-night search was reassigned. Reload.')
            c['followup'] = read_json(path / track / 'followup.json')
            for result_file in sorted((path / track / 'nights').glob('*/result.json')):
                result = read_json(result_file)
                if result.get('source_files'):
                    folder = self.root / 'followup' / c['id'] / result_file.parent.name
                    if not (folder / 'result.json').exists(): self._retain_result(path, result.get('search', {}), result, folder)
            if c['followup']['state'] == 'ready': c['followup_lease'] = None

    def followup_token(self, path, track):
        with self.transaction() as state:
            c = self.candidate(state, path, track)
            return (c.get('followup_lease') or {}).get('token') if c else None

    def validate_followup(self, path, track, token):
        with self.transaction() as state:
            c = self.candidate(state, path, track)
            if not c: return
            lease = c.get('followup_lease')
            if not self.alive(lease) or lease['holder'] != self.identity(path) or lease['token'] != token:
                raise ArchiveError('This additional-night search was reassigned. Reload.')
