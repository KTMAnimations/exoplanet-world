"""Durable human flags, separate from automatic field completion and catalog clearance."""
import base64
import io
import math
import re
from pathlib import Path
from astropy.time import Time
from PIL import Image
from .archive import ArchiveError
from . import device, known
from .browser_pixels import sky_marks
from ..rubin.storage import atomic_json, read_json, digest, now, file_hash


def record_review(manager,path,flag,track):
    try: manager.review(path.parent.name,path.name,track,flag['decision'],observer_code=flag['observer_code'],reviewer_id=flag['reviewer_id'])
    except ArchiveError as error:
        # A personal flag remains valid even when independent review slots are
        # occupied. It must not displace another observer's assignment.
        flag['review_note']=str(error)


def directory(path, packet_id):
    device.packet(path,packet_id)
    return path/'device'/packet_id/'findings'


def get(path, packet_id, identity):
    if not re.fullmatch('[a-f0-9]{20}',identity): raise ArchiveError('Finding not found')
    value=read_json(directory(path,packet_id)/f'{identity}.json')
    if not value: raise ArchiveError('Finding not found')
    return value


def listing(manager, owner):
    return sorted([read_json(f) for f in manager.directory(owner).glob('*/device/*/findings/*.json')],key=lambda f:f['updated_at'],reverse=True)


def save(manager,path,packet_id,marks,decision,observer_code,reviewer_id):
    if reviewer_id!=path.parent.name or not re.fullmatch('[A-Z0-9]{1,10}',observer_code):
        raise ArchiveError('A valid authenticated observer code is required')
    work=device.packet(path,packet_id)
    if not 2<=len(marks)<=8 or len({m['index'] for m in marks})!=len(marks): raise ArchiveError('Mark the object in two different frames')
    if any(not 0<=m['index']<len(work['rows']) or not all(math.isfinite(m[k]) and 0<=m[k]<=1 for k in ('x','y')) for m in marks):
        raise ArchiveError('Mark positions inside the supplied frames')
    marks=sorted(marks,key=lambda m:m['index'])
    identity=digest([packet_id,marks,reviewer_id])[:20];file=directory(path,packet_id)/f'{identity}.json'
    old=read_json(file);stamp=now()
    if not old and len(list(file.parent.glob('*.json')))>=100: raise ArchiveError('This field already has 100 saved flags; review those before adding more')
    value={**(old or {}),'id':identity,'job_id':path.name,'packet_id':packet_id,'search':work['search'],'marks':marks,
           'decision':decision,'observer_code':observer_code,'reviewer_id':reviewer_id,'updated_at':stamp,
           'created_at':(old or {}).get('created_at',stamp),'state':(old or {}).get('state','pending'),
           'method_sha256':file_hash(Path(__file__).with_name('manual_pixels.py'))}
    if old and old['decision']!=decision:
        value['history']=[*old.get('history',[]),{k:old[k] for k in ('decision','observer_code','updated_at')}]
    atomic_json(file,value)  # The human report survives analysis errors and lease expiry.
    if old and old.get('track_id') and any(t['id']==old['track_id'] for t in (manager.get(path.parent.name,path.name).get('result') or {}).get('tracks',[])):
        record_review(manager,path,value,old['track_id']);atomic_json(file,value)
    if decision=='unreviewed' or (old and old.get('result')): return value
    target=work['target'];result_dir=path/'fields'/f"{target['index']:04d}" if target['kind']=='survey' else path
    measured=read_json(result_dir/'result.json',{})
    from .survey import separation
    positions=sky_marks(work,marks)
    matches=[t for t in measured.get('tracks',[]) if all(any(o['exposure']==m['exposure'] and separation(o['ra'],o['dec'],m['ra'],m['dec'])*3600<=6 for o in t['observations']) for m in positions)]
    own_tracks=(manager.get(path.parent.name,path.name).get('result') or {}).get('tracks',[])
    if len(matches)==1 and (matches[0]['catalog_status']!='unmatched' or any(t['id']==matches[0]['id'] for t in own_tracks)):
        value.update(state='ready',result={'track':matches[0],'source':'Saved pixel measurements','source_sha256':digest(measured)},track_id=matches[0]['id'])
        atomic_json(file,value)
        if any(t['id']==matches[0]['id'] for t in (manager.get(path.parent.name,path.name).get('result') or {}).get('tracks',[])):
            record_review(manager,path,value,matches[0]['id']);atomic_json(file,value)
    return value


def pending(path, packet_id):
    return any(f.get('decision')!='unreviewed' and f.get('state') in {'pending','needs_review','failed'} for f in [read_json(p) for p in directory(path,packet_id).glob('*.json')])


def complete(manager,path,packet_id,identity,submission):
    flag=get(path,packet_id,identity);work=device.packet(path,packet_id)
    if flag['decision']=='unreviewed': raise ArchiveError('This flag was undone')
    fingerprint=digest(submission)
    if flag.get('submission_sha256') and flag['state']=='ready':
        if flag['submission_sha256']!=fingerprint:raise ArchiveError('A different measurement was already saved for this flag')
        return flag
    if submission.get('packet_sha256')!=work['sha256'] or submission.get('method_sha256')!=file_hash(Path(__file__).with_name('manual_pixels.py')):
        raise ArchiveError('Analysis version or source changed; retry the saved flag')
    result=submission.get('result',{});track=result.get('track');stamp=now()
    images=result.get('images',{})
    if track:
        obs=track.get('observations',[]);rows={r['obs_id']:r for r in work['rows']}
        if not 4<=len(obs)<=8 or len({o.get('exposure') for o in obs})!=len(obs): raise ArchiveError('Four independent measured exposures are required')
        from .survey import separation
        for o in obs:
            row=rows.get(o.get('exposure'))
            if not row or not all(isinstance(o.get(k),(int,float)) and math.isfinite(o[k]) for k in ('ra','dec','mjd_utc','uncertainty_arcsec')): raise ArchiveError('Invalid measured position')
            midpoint=float(Time(row['date_obs'],scale='utc').mjd)+float(row['exptime'])/172800
            if abs(o['mjd_utc']-midpoint)*86400>1.01 or o['uncertainty_arcsec']<.3 or not 0<=o['ra']<360 or not -90<=o['dec']<=90 or separation(o['ra'],o['dec'],work['search']['ra'],work['search']['dec'])>.075:
                raise ArchiveError('Measurements disagree with the source field')
        sources=[read_json(path/'device'/packet_id/f'file-{i}.json') for i in range(len(work['files']))] if work.get('lazy_sources') else work['files']
        if any(f is None for f in sources): raise ArchiveError('Source images and masks are required')
        catalogs={}
        for i in range(len(work['rows'])):
            check=read_json(path/'device'/packet_id/f'known-{i}.json')
            if check: catalogs[check['exposure']]=check['objects']
        track={k:v for k,v in track.items() if k not in {'review','images','followup','shared_review','shared_id','catalog_status','catalog_id','known_object_check'}}
        track.update(known.classify(obs,catalogs));track['id']=digest([identity,obs])[:20]
        encoded=images.get('frames',[]);info=images.get('manifest',{})
        if len(encoded)!=len(obs) or len(info.get('frames',[]))!=len(obs): raise ArchiveError('Complete measured images are required')
        frames=[]
        for data in encoded:
            try:
                raw=base64.b64decode(data,validate=True)
                if len(raw)>200_000: raise ValueError()
                with Image.open(io.BytesIO(raw)) as image:
                    if image.size!=(320,320) or image.mode!='L': raise ValueError()
                    image.verify()
                frames.append(raw)
            except Exception: raise ArchiveError('Invalid measured image') from None
        target=path/track['id'];target.mkdir(parents=True,exist_ok=True)
        for i,raw in enumerate(frames): (target/f'frame-{i}.png').write_bytes(raw)
        atomic_json(target/'images.json',{**info,'state':'ready'})
        aggregate=read_json(path/'result.json') or {'tracks':[],'fields':[],'detections':0,'source':{},'coordinate_frame':'ICRS','time_scale':'UTC','observatory':{'mpc_code':'W84'}}
        if not any(t['id']==track['id'] for t in aggregate['tracks']):
            aggregate['tracks'].append({**track,'human_flag':identity,'search_field':work['search']})
        atomic_json(path/'result.json',aggregate)
        can_review=True
        if track['catalog_status']=='unmatched':
            with manager.shared.transaction() as state:
                candidate=manager.shared._candidate(state,path,track,target)
                if candidate:
                    occupied=manager.shared._occupied(candidate)
                    can_review=path.parent.name in occupied or len(occupied)<2
                    if can_review:candidate['assignments'][path.parent.name]={**manager.shared.lease(path),'role':'independent' if occupied-{path.parent.name} else 'first'}
        if can_review:record_review(manager,path,flag,track['id'])
        result={**result,'track':track,'source_files':sources,'validation':'Source/time/catalog validation; device astrometry is not independently replicated.'}
    result={k:v for k,v in result.items() if k!='images'}
    value={**flag,'state':'ready' if track else 'needs_review','result':result,'updated_at':stamp,'execution':'browser','submission_sha256':fingerprint}
    if track: value['track_id']=track['id']
    atomic_json(directory(path,packet_id)/f'{identity}.json',value)
    return value
