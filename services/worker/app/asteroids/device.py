"""Archive I/O and bounded persistence for device-computed pixel measurements.

No detector, image registration, track linker or orbit solver runs here.
Device measurements remain unconfirmed; format/source checks are not replication.
"""
from __future__ import annotations
import base64
import io
import math
from pathlib import Path
import re
import shutil
import threading
from uuid import uuid4
from astropy.time import Time
from PIL import Image
from .archive import ArchiveError
from . import fields, identification, known
from ..rubin.storage import atomic_json, read_json, digest, file_hash, now

SOURCES = ('pixels.py','fields.py','known.py','linker.py')
_source_slots = threading.BoundedSemaphore(4)
_source_locks = [threading.Lock() for _ in range(32)]


def source_hashes():
    return {name:file_hash(Path(__file__).with_name(name)) for name in SOURCES}


def migrate(manager, path):
    record = read_json(path/'job.json')
    if record.get('execution') == 'browser': return
    manager._update(path, execution='browser', state='ready', message='Load a field to analyze on this device')
    for p in path.glob('*/followup.json'):
        state = read_json(p)
        if state['state'] in {'queued','running'}: atomic_json(p,{**state,'state':'pending','message':'Additional nights ready to search on this device'})


def request(manager, path, track=None, *, stream=False, discovery=False, visual=False):
    migrate(manager,path)
    record = read_json(path/'job.json')
    if record['state'] in {'queued','running'}: return
    pending = read_json(path/'device-work.json')
    if pending and pending.get('target', {}).get('kind') == 'survey' and not pending.get('committed') and not pending.get('superseded'):
        try:
            if pending.get('shared_claim'): manager.shared.validate(path, pending['shared_claim'])
            else: manager.shared.adopt(path, pending)
        except ArchiveError:
            atomic_json(path/'device-work.json', {**pending, 'superseded': True})
            pending = None
    if pending and pending.get('target', {}).get('kind') == 'followup' and not pending.get('committed') and not pending.get('superseded'):
        try: manager.shared.validate_followup(path, pending['target']['track'], pending.get('shared_followup'))
        except ArchiveError:
            atomic_json(path/'device-work.json', {**pending, 'superseded': True})
            pending = None
    if pending and not pending.get('committed') and not pending.get('superseded') and pending.get('target',{}).get('track') == track:
        if pending.get('lazy_sources') and not stream: raise ArchiveError('Reload this tab to open the new image viewer')
        manager._update(path,state='ready',device_target=pending['target'],message='Ready to analyze on this device'); return
    if path in manager.active_paths: raise ArchiveError('Previous archive work is stopping. Retry loading the field in a moment.')
    if track:
        review = read_json(path/'reviews.json',{}).get(track,{})
        state = read_json(path/track/'followup.json')
        if review.get('decision') != 'keep' or not state or state['cursor'] >= len(state['fields']):
            raise ArchiveError('No pending additional nights for this accepted candidate')
        if not manager.shared.followup(path, track): return
        state = read_json(path/track/'followup.json')
        target = {'kind':'followup','track':track,'index':state['cursor']}
    else:
        target = {'kind':'survey' if record.get('survey') else 'field', 'index':record.get('survey',{}).get('cursor',0)}
    if pending: atomic_json(path/'device-work.json',{**pending,'superseded':True})
    manager._update(path,state='queued',device_target=target,device_stream=stream,device_discovery=bool(discovery),device_visual=bool(visual),message='Finding public images for this device')


def prepare(manager, path):
    record = read_json(path/'job.json'); target = record['device_target']; index = target['index']
    check = lambda: manager.checkpoint(path)
    if target['kind'] == 'followup':
        state = read_json(path/target['track']/'followup.json')
        if read_json(path/'reviews.json',{}).get(target['track'],{}).get('decision') != 'keep': raise ArchiveError('Classification revised')
        search = state['fields'][index]; directory = path/target['track']/'nights'/f'{index:02d}'
    elif target['kind'] == 'survey':
        allocation = manager.shared.allocate(path, check, reviews=not record.get('device_discovery', False),visual=record.get('device_visual',False),
                                             refill=not record.get('autonomous'))
        if allocation is None: return
        search, claim = allocation
        inventory = read_json(path/'search-plan.json', {'fields': [], 'sources': []})
        if index < len(inventory['fields']): inventory['fields'][index] = search
        else: inventory['fields'].append(search)
        atomic_json(path/'search-plan.json', inventory)
        directory = path/'fields'/f'{index:04d}'
    else: search = record['search']; directory = path
    check()
    cached=manager.shared.cached_packet(search) if record.get('device_visual') else None
    rows,selection = (cached['rows'],cached['selection']) if cached else fields.metadata(search,directory/'metadata')
    # Publish metadata first. The device requests image bytes as needed; masks
    # are not downloaded unless the user asks for scientific analysis.
    files = [{'row':i,'kind':kind,'archive_url':url} for i,row in enumerate(rows)
             for kind,url in [('image',row['access_url']),('mask',row['mask_url'])]]
    # Existing open tabs still use the previous complete-packet protocol.
    streaming = bool(record.get('device_stream'))
    if not streaming:
        for item in files:
            check(); stored,receipt = fields.fetch(item['archive_url'],search,directory/'fields')
            item.update(receipt=receipt,stored_sha256=file_hash(stored),bytes=stored.stat().st_size,stored_path=str(stored.relative_to(path)))
    check()
    packet = {'id':uuid4().hex[:20],'target':target,'search':search,'rows':rows,'selection':selection,'files':files,
              'implementation_sha256':source_hashes(),'prepared_at':now(),'lazy_sources':streaming}
    if target['kind'] == 'survey': packet['shared_claim'] = claim
    if target['kind'] == 'followup': packet['shared_followup'] = manager.shared.followup_token(path, target['track'])
    packet['sha256'] = digest(packet)
    atomic_json(path/'device'/packet['id']/'packet.json',packet)
    atomic_json(path/'device-work.json',packet)
    manager._update(path,state='ready',message='Ready to view on this device')


def packet(path, identity):
    if not re.fullmatch('[a-f0-9]{20}',identity): raise ArchiveError('Device field not found')
    value = read_json(path/'device'/identity/'packet.json')
    if not value: raise ArchiveError('Device field not found')
    return value


def asset(path, identity, slot):
    work = packet(path,identity)
    if not 0 <= slot < len(work['files']): raise ArchiveError('Source image not found')
    item = work['files'][slot] if not work.get('lazy_sources') else read_json(path/'device'/identity/f'file-{slot}.json')
    if not item: raise ArchiveError('Retrieve the source image before opening it')
    target = path/item['stored_path']
    if target.is_symlink() or not target.is_file() or file_hash(target) != item['stored_sha256']:
        raise ArchiveError('Source image failed its checksum')
    return target


def source(manager, path, identity, slot):
    work = packet(path,identity)
    if not 0 <= slot < len(work['files']): raise ArchiveError('Source image not found')
    if not work.get('lazy_sources'):
        asset(path,identity,slot)
        return work['files'][slot]
    item = work['files'][slot]
    # Identical sources share a lock; unrelated image downloads can overlap.
    with _source_slots, _source_locks[int(digest([str(path),item['archive_url']])[:8],16)%len(_source_locks)]:
        receipt_path = path/'device'/identity/f'file-{slot}.json'
        saved = read_json(receipt_path)
        if saved:
            asset(path,identity,slot)
            return saved
        from .findings import pending
        from .preliminary import pending as checking
        flagged = pending(path, identity) or checking(path, identity)
        if work.get('shared_claim') and not flagged: manager.shared.validate(path, work['shared_claim'])
        current = read_json(path/'device-work.json',{})
        if not flagged and (current.get('id') != identity or current.get('superseded')):
            raise ArchiveError('This field is no longer selected')
        if not flagged: manager.checkpoint(path)
        elif sum(p.stat().st_size for p in path.rglob('*') if p.is_file())>2*1024**3 or shutil.disk_usage(manager.root).free<512*1024**2:
            raise ArchiveError('Image retrieval paused at the storage limit; your flag is retained')
        target = work['target']; index = target['index']
        directory = path/target['track']/'nights'/f'{index:02d}' if target['kind']=='followup' else path/'fields'/f'{index:04d}' if target['kind']=='survey' else path
        cached=manager.shared.cached_source(work['search'],item['archive_url'])
        if cached:
            stored,record=cached;receipt=record['receipt']
            destination=directory/'fields'/(record['stored_sha256']+'.fits.gz');destination.parent.mkdir(parents=True,exist_ok=True)
            if not destination.exists():
                try: destination.hardlink_to(stored)
                except OSError: shutil.copyfile(stored,destination)
            stored=destination
        else: stored,receipt = fields.fetch(item['archive_url'],work['search'],directory/'fields')
        saved = {**item,'receipt':receipt,'stored_sha256':file_hash(stored),'bytes':stored.stat().st_size,'stored_path':str(stored.relative_to(path))}
        atomic_json(receipt_path,saved)
        return saved


def catalog(path, identity, row):
    work = packet(path,identity)
    if not 0 <= row < len(work['rows']): raise ArchiveError('Source exposure not found')
    source = work['rows'][row]; mjd = float(Time(source['date_obs'],scale='utc').mjd)+float(source['exptime'])/172800
    data,receipt = known.cone(work['search']['ra'],work['search']['dec'],mjd,path/'device'/identity/'known')
    response = {'exposure':source['obs_id'],'mjd_utc':mjd,'objects':data,'receipt':receipt}
    atomic_json(path/'device'/identity/f'known-{row}.json',response)
    return response


def commit(manager, path, identity, submission):
    work = packet(path, identity)
    if work['target']['kind'] not in {'survey', 'followup'}:
        return _commit(manager, path, identity, submission)
    with manager.shared.transaction():
        receipt = read_json(path/'device'/identity/'committed.json')
        target = work['target']
        directory = path/target['track']/'nights'/f"{target['index']:02d}" if target['kind']=='followup' else path/'fields'/f"{target['index']:04d}"
        intent = read_json(path/'device'/identity/'committing.json', {})
        saved = read_json(directory/'result.json', {})
        checkpoint = read_json(path/target['track']/'followup.json', {}) if target['kind']=='followup' else read_json(path/'result.json', {}).get('survey_checkpoint', {})
        recovering = (intent.get('sha256') == digest(submission) and saved.get('device_packet_sha256') == work['sha256']
                      and checkpoint.get('cursor', 0) > target['index'])
        if not receipt and not recovering:
            if work['target']['kind'] == 'survey':
                claim = work.get('shared_claim') or manager.shared.adopt(path, work)
                manager.shared.validate(path, claim)
            else: manager.shared.validate_followup(path, work['target']['track'], work.get('shared_followup'))
        _commit(manager, path, identity, submission)
        # Repair a crash after the private result/receipt was written but before
        # the global registry transaction became durable.
        if target['kind'] == 'survey':
            from .shared import field_key
            with manager.shared.transaction() as state:
                if not state['fields'].get(field_key(work['search']), {}).get('complete'):
                    manager.shared.publish(path, work, read_json(directory/'result.json'), directory)


def _commit(manager, path, identity, submission):
    work = packet(path,identity); result = submission.get('result'); images = submission.get('images',{})
    receipt_path = path/'device'/identity/'committed.json'
    checksum = digest(submission); receipt = read_json(receipt_path)
    if receipt:
        if receipt['sha256'] != checksum: raise ArchiveError('A different result was already saved for this field')
        return
    intent_path = receipt_path.with_name('committing.json'); intent = read_json(intent_path)
    if intent and intent['sha256'] != checksum: raise ArchiveError('A different result is already being saved')
    target = work['target']; index = target['index']
    saved_directory = path/target['track']/'nights'/f'{index:02d}' if target['kind']=='followup' else path/'fields'/f'{index:04d}'
    saved = read_json(saved_directory/'result.json',{})
    cursor = read_json(path/target['track']/'followup.json',{}).get('cursor',0) if target['kind']=='followup' else read_json(path/'result.json',{}).get('survey_checkpoint',{}).get('cursor',0)
    if intent and cursor > index and saved.get('device_packet_sha256') == work['sha256']:
        # Recovery after publishing a field but before the final receipt write.
        atomic_json(receipt_path,{'sha256':checksum,'saved_at':now()})
        current = read_json(path/'device-work.json',{})
        if current.get('id') == identity:
            atomic_json(path/'device-work.json',{**current,'committed':True})
            recovered = read_json(path/'result.json',{}).get('survey_checkpoint')
            manager._update(path,state='ready',message='Field analyzed on this device',**({'survey':recovered} if recovered else {}))
        return
    current = read_json(path/'device-work.json',{})
    if current.get('superseded') or current.get('id') != identity or submission.get('packet_sha256') != work['sha256']:
        raise ArchiveError('This device result belongs to an older field. Reload.')
    if not isinstance(result,dict) or result.get('implementation_sha256') != work['implementation_sha256'] or work['implementation_sha256'] != source_hashes():
        raise ArchiveError('Scientific source changed. Reload and analyze the field again.')
    source_files = [read_json(path/'device'/identity/f'file-{i}.json') for i in range(len(work['files']))] if work.get('lazy_sources') else work['files']
    if any(f is None for f in source_files): raise ArchiveError('All images and quality masks are required before saving analysis')
    tracks = result.get('tracks')
    if not isinstance(tracks,list) or len(tracks)>100 or not isinstance(images,dict): raise ArchiveError('Invalid device result')
    rows = {r['obs_id']:r for r in work['rows']}; catalogs = {}; receipts = []
    for i in range(len(work['rows'])):
        saved = read_json(path/'device'/identity/f'known-{i}.json')
        if saved: catalogs[saved['exposure']] = saved['objects']; receipts.append(saved['receipt'])
    from .survey import separation
    sanitized = []
    for track in tracks:
        identity_track = track.get('id',''); obs = track.get('observations',[])
        if not re.fullmatch('[a-f0-9]{20}',identity_track) or not 4 <= len(obs) <= 8 or len({o.get('exposure') for o in obs}) != len(obs):
            raise ArchiveError('Invalid measured tracklet')
        for o in obs:
            row = rows.get(o.get('exposure')); values = [o.get(k) for k in ('ra','dec','mjd_utc','uncertainty_arcsec')]
            if not row or not all(isinstance(v,(int,float)) and math.isfinite(v) for v in values): raise ArchiveError('Invalid measured position')
            midpoint = float(Time(row['date_obs'],scale='utc').mjd)+float(row['exptime'])/172800
            if (abs(o['mjd_utc']-midpoint)*86400 > 1.01 or o['uncertainty_arcsec'] < .3
                or not 0 <= o['ra'] < 360 or not -90 <= o['dec'] <= 90
                or separation(o['ra'],o['dec'],work['search']['ra'],work['search']['dec']) > .075):
                raise ArchiveError('Measurements do not agree with the supplied field and exposure times')
        checked = {k:v for k,v in track.items() if k not in {'review','followup','images','known_object_check','catalog_status','catalog_id','catalog_name'}}
        checked.update(identification.classify(obs,catalogs)); sanitized.append(checked)
    if len({t['id'] for t in sanitized}) != len(sanitized): raise ArchiveError('Duplicate measured tracks')
    target = work['target']; record = read_json(path/'job.json'); index = target['index']
    directory = path/target['track']/'nights'/f'{index:02d}' if target['kind']=='followup' else path/'fields'/f'{index:04d}' if target['kind']=='survey' else path
    if target['kind']=='followup' and read_json(path/'reviews.json',{}).get(target['track'],{}).get('decision') != 'keep': raise ArchiveError('Classification revised')
    # Validate all PNGs before publishing any reviewable track. Pixel measurements
    # originate on the device; source/shape checks do not prove their truth.
    staged = []
    for t in sanitized:
        if t['catalog_status'] not in {'unmatched','ambiguous'} or target['kind']=='followup': continue
        # Ambiguous tracks' images are optional: older pages do not send them.
        if t['catalog_status'] == 'ambiguous' and t['id'] not in images: continue
        display = images.get(t['id'],{}); frames = display.get('frames',[]); info = display.get('manifest',{})
        if len(frames) != len(t['observations']) or len(info.get('frames',[])) != len(frames): raise ArchiveError('Complete candidate images are required')
        for i,encoded in enumerate(frames):
            try:
                raw = base64.b64decode(encoded,validate=True)
                if len(raw)>200_000 or not raw.startswith(b'\x89PNG\r\n\x1a\n'): raise ValueError()
                with Image.open(io.BytesIO(raw)) as image:
                    if image.size != (320,320) or image.mode != 'L': raise ValueError()
                    image.verify()
            except Exception: raise ArchiveError('Candidate image failed validation') from None
            staged.append((directory/t['id']/f'frame-{i}.png',raw))
        info = {**info,'state':'ready'}
        staged.append((directory/t['id']/'images.json',info))
    atomic_json(intent_path,{'sha256':checksum})
    for filename,value in staged:
        filename.parent.mkdir(parents=True,exist_ok=True)
        if isinstance(value,bytes): filename.write_bytes(value)
        else: atomic_json(filename,value)
    result = {**result,'tracks':sanitized,'known_object_queries':receipts,'execution':'browser','source_files':source_files,
              'device_packet_sha256':work['sha256'],'device_validation':'Source, bounds, timestamps, catalog and image-format checks; device pixel measurements are not independently replicated.'}
    atomic_json(directory/'result.json',result)
    shared_tracks = manager.shared.publish(path, work, result, directory) if target['kind']=='survey' else sanitized
    if target['kind']=='followup':
        state_path = path/target['track']/'followup.json'; state = read_json(state_path)
        if state['cursor'] != index: raise ArchiveError('The additional-night search has advanced')
        candidates = [t for t in sanitized if t['catalog_status']=='unmatched']
        if candidates: state['groups'].append({'date':work['search']['date'],'tracks':candidates,'source_sha256':digest(result)})
        else: state['failures'].append({'date':work['search']['date'],'reason':'No catalog-cleared tracklets in this field'})
        state['cursor'] += 1; state['state'] = 'ready' if state['cursor'] == len(state['fields']) else 'pending'
        state['message'] = 'Additional-night search complete' if state['state']=='ready' else 'Additional nights ready to search on this device'
        atomic_json(state_path,state)
        manager.shared.publish_followup(path, target['track'])
    elif target['kind']=='survey':
        from .survey import duplicate
        aggregate = read_json(path/'result.json') or {**result,'tracks':[],'fields':[],'detections':0}
        status = aggregate.get('survey_checkpoint', record['survey'])
        if status['cursor'] != index: raise ArchiveError('The archive search has advanced')
        new = 0
        shared_ids = {t['id']: t for t in shared_tracks}
        for t in sanitized:
            if t['catalog_status']=='catalog_match': status['known']+=1; continue
            if t['catalog_status']!='unmatched': status['unchecked']+=1; continue
            if t['id'] not in shared_ids or any(duplicate(t,old) for old in aggregate['tracks']): status['duplicates']+=1; continue
            t = shared_ids[t['id']]
            (path/t['id']).mkdir(exist_ok=True)
            for f in (directory/t['id']).glob('*'):
                if f.suffix=='.png' or f.name=='images.json': shutil.copyfile(f,path/t['id']/f.name)
            aggregate['tracks'].append({**t,'search_field':work['search'],'survey_field':index}); new+=1
        status['cursor']+=1; status['searched']+=1
        aggregate['detections']+=result.get('detections',0)
        aggregate['fields'].append({'index':index,'search':work['search'],'state':'ready','candidates':new,'source_sha256':digest(result),'execution':'browser'})
        aggregate['survey_checkpoint']=dict(status); aggregate['execution']='browser'
        atomic_json(path/'result.json',aggregate); manager._update(path,survey=status)
    else: atomic_json(path/'result.json',result)
    atomic_json(receipt_path,{'sha256':checksum,'saved_at':now()})
    atomic_json(path/'device-work.json',{**work,'committed':True})
    manager._update(path,state='ready',message='Field analyzed on this device')


def skip(manager,path,reason, *, viewed=False, retry_seconds=3600, reporter=None):
    record=read_json(path/'job.json'); work=read_json(path/'device-work.json',{})
    if record.get('execution')!='browser' or record['state'] in {'queued','running'}: raise ArchiveError('Wait for image retrieval before skipping a field')
    target=record.get('device_target')
    if not target: raise ArchiveError('No device field is selected')
    index=target['index']; reason=str(reason or record['message'])[:500]
    if target['kind']=='followup':
        p=path/target['track']/'followup.json'; state=read_json(p)
        if state['cursor']!=index: raise ArchiveError('This additional night was already processed')
        state['failures'].append({'date':state['fields'][index]['date'],'reason':reason})
        manager.shared.validate_followup(path, target['track'], work.get('shared_followup'))
        state['cursor']+=1; state['state']='ready' if state['cursor']==len(state['fields']) else 'pending'; atomic_json(p,state)
        manager.shared.publish_followup(path, target['track'])
    elif target['kind']=='survey':
        manager.shared.release(path, viewed=viewed, failed=not viewed, retry_seconds=retry_seconds, reporter=reporter)
        inventory=read_json(path/'search-plan.json')
        if not inventory or index>=len(inventory['fields']): raise ArchiveError('No field was selected; retry archive planning')
        status=record['survey']
        if status['cursor']!=index: raise ArchiveError('This field was already processed')
        status['cursor']+=1
        category = 'skipped' if viewed else 'failed'
        status[category]=status.get(category,0)+1
        result=read_json(path/'result.json')
        if result:
            result['fields'].append({'index':index,'state':category,'reason':reason,'execution':'browser'})
            result['survey_checkpoint']=dict(status);atomic_json(path/'result.json',result)
        atomic_json(path/'fields'/f'{index:04d}'/('viewed.json' if viewed else 'device-failure.json'),{'reason':reason,'recorded_at':now()})
        manager._update(path,survey=status)
    else: raise ArchiveError('Choose a different custom field to continue')
    if work: atomic_json(path/'device-work.json',{**work,'superseded':True})
    manager._update(path,state='ready',message='Field skipped; saved evidence retained')
