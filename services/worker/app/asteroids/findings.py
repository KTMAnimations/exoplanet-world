"""Durable human flags, separate from automatic field completion and catalog clearance."""
import base64
import io
import math
import re
import time
from pathlib import Path
from astropy.time import Time
from PIL import Image
from .archive import ArchiveError
from . import calibration, device, identification
from ..rubin.storage import atomic_json, read_json, digest, now, file_hash

SAME_MARK = .012  # Fraction of the 6-arcminute preview, about 4″.
SAME_TRACK_ARCSEC = 2.0


def record_review(manager,path,flag,track):
    try: manager.review(path.parent.name,path.name,track,flag['decision'],observer_code=flag['observer_code'],reviewer_id=flag['reviewer_id'])
    except ArchiveError as error:
        # A personal flag remains valid even when independent review slots are
        # occupied. It must not displace another observer's assignment.
        flag['review_note']=str(error)


def share(manager,path,track):
    """Offer an unidentified object for independent review; False when both review slots are taken."""
    with manager.shared.transaction() as state:
        candidate=manager.shared._candidate(state,path,track,path/track['id'])
        if not candidate:return True
        occupied=manager.shared._occupied(candidate)
        if path.parent.name not in occupied and len(occupied)>=2:return False
        candidate['assignments'][path.parent.name]={**manager.shared.lease(path),'role':'independent' if occupied-{path.parent.name} else 'first'}
        return True


def pending_rechecks(manager,limit=3):
    """Ambiguous tracks, flagged by people or found in Rubin tiles, without current JPL evidence yet."""
    def due(track):
        """('fetch',) for a new lookup, (evidence,) to re-decide saved evidence, or None."""
        check=track.get('jpl_check') or {}
        if check and track.get('catalog_status')!='ambiguous':return None
        if check.get('state')=='complete':
            # Saved evidence the current rules decide without new lookups.
            return (check,) if identification.resolve({**track,'catalog_status':'ambiguous'})['catalog_status']!='ambiguous' else None
        if check.get('state')=='skipped' or check.get('retry_after',0)>time.time():return None
        if identification.resolve(track)['catalog_status']=='ambiguous':return ('fetch',)
        # A label saved under older rules that the current rules settle without JPL.
        return ({},) if track.get('catalog_status')=='ambiguous' else None
    items=[]
    for file in sorted(manager.root.glob('*/*/device/*/findings/*.json')):
        flag=read_json(file) or {};track=(flag.get('result') or {}).get('track')
        if track and flag.get('state')=='ready' and flag.get('decision') in {'keep','unsure'} and (need:=due(track)):
            items.append({'path':file.parents[3],'packet':file.parents[1].name,'flag':flag['id'],'track':track,'observer':'W84','evidence':None if need[0]=='fetch' else need[0]})
    # Rubin tiles keep their tracks only in the job result; their SkyBoT checks use X05.
    for file in sorted(manager.root.glob('*/*/job.json')):
        if not (read_json(file) or {}).get('rubin'):continue
        for track in (read_json(file.parent/'result.json') or {}).get('tracks',[]):
            if not track.get('human_flag') and (need:=due(track)):
                items.append({'path':file.parent,'packet':None,'flag':None,'track':track,'observer':'X05','evidence':None if need[0]=='fetch' else need[0]})
    # Automatic searches queue the fields whose tracks SkyBoT left ambiguous.
    for file in sorted(manager.root.glob('*/*/autonomous-rechecks.json')):
        for index in (read_json(file) or {}).get('fields',[]):
            for track in (read_json(file.parent/'fields'/f'{index:04d}'/'result.json') or {}).get('tracks',[]):
                if (need:=due(track)):
                    items.append({'path':file.parent,'packet':None,'flag':None,'field':index,'track':track,'observer':'W84','evidence':None if need[0]=='fetch' else need[0]})
            if len(items)>=limit:break
    return items[:limit]


def apply_recheck(manager,item,evidence):
    """Save JPL evidence on a track; a flagged object it clears becomes a shared candidate."""
    path,track_id=item['path'],item['track']['id']
    with manager.lock:
        if item.get('field') is not None:
            file=path/'fields'/f"{item['field']:04d}"/'result.json';saved=read_json(file,{}) or {}
            entry=next((t for t in saved.get('tracks',[]) if t['id']==track_id),None)
            if not entry:return
            entry.update(identification.resolve({**entry,'catalog_status':'ambiguous',**({'jpl_check':evidence} if evidence else {})}))
            atomic_json(file,saved)
            manager.autonomous.rechecked(path,item['field'])
            return
        aggregate=read_json(path/'result.json',{})
        if not item['flag']:
            entry=next((t for t in aggregate.get('tracks',[]) if t['id']==track_id and not t.get('human_flag')),None)
            if not entry:return
            entry.update(identification.resolve({**entry,'catalog_status':'ambiguous',**({'jpl_check':evidence} if evidence else {})}))
            atomic_json(path/'result.json',aggregate)
            count=sum(t['catalog_status']=='unmatched' for t in aggregate['tracks'])
            message=read_json(path/'job.json',{}).get('message','')
            if re.match(r'\d+ unlinked tracks? to confirm',message):
                manager._update(path,message=re.sub(r'^\d+ unlinked tracks? to confirm',f"{count} unlinked track{'' if count==1 else 's'} to confirm",message))
            return
        packet_id,identity=item['packet'],item['flag']
        flag=get(path,packet_id,identity);track=(flag.get('result') or {}).get('track')
        if not track or track['id']!=track_id or flag['decision'] not in {'keep','unsure'}:return
        track=identification.resolve({**track,'catalog_status':'ambiguous',**({'jpl_check':evidence} if evidence else {})})
        flag={**flag,'result':{**flag['result'],'track':track}}
        atomic_json(directory(path,packet_id)/f'{identity}.json',flag)
        entry=next((t for t in aggregate.get('tracks',[]) if t['id']==track_id and t.get('human_flag')==identity),None)
        if not entry:return  # A repeat flag of an object already flagged keeps no candidate.
        entry.update({k:track.get(k) for k in ('catalog_status','catalog_id','catalog_name','known_object_check','jpl_check')})
        atomic_json(path/'result.json',aggregate)
        if track['catalog_status']=='unmatched' and share(manager,path,track):record_review(manager,path,flag,track_id)


def directory(path, packet_id):
    device.packet(path,packet_id)
    return path/'device'/packet_id/'findings'


def get(path, packet_id, identity):
    if not re.fullmatch('[a-f0-9]{20}',identity): raise ArchiveError('Finding not found')
    value=read_json(directory(path,packet_id)/f'{identity}.json')
    if not value: raise ArchiveError('Finding not found')
    return value


def flags(path,packet_id):
    return [f for p in directory(path,packet_id).glob('*.json') if (f:=read_json(p))]


def _path(work,flag):
    track=(flag.get('result') or {}).get('track')
    from .previews import measured_positions
    return measured_positions(work,track['observations']) if track else flag['marks']


def near(work,marks,path):
    """Whether new marks lie on another object's straight path at the same exposure times."""
    times=[float(Time(r['date_obs'],scale='utc').mjd) for r in work['rows']]
    points=[(times[m['index']],m['x'],m['y']) for m in path]
    if len({t for t,_,_ in points})<2:return False
    mean=[sum(p[k] for p in points)/len(points) for k in range(3)]
    spread=sum((t-mean[0])**2 for t,_,_ in points)
    slope=[sum((p[0]-mean[0])*(p[k]-mean[k]) for p in points)/spread for k in (1,2)]
    return all(math.hypot(mean[1]+slope[0]*(times[m['index']]-mean[0])-m['x'],mean[2]+slope[1]*(times[m['index']]-mean[0])-m['y'])<=SAME_MARK for m in marks)


def same_track(a,b):
    from .survey import separation
    other={o['exposure']:o for o in b['observations']}
    shared=[(o,other[o['exposure']]) for o in a['observations'] if o['exposure'] in other]
    return len(shared)>=3 and all(separation(o['ra'],o['dec'],p['ra'],p['dec'])*3600<=SAME_TRACK_ARCSEC for o,p in shared)


def mark_duplicates(items):
    """Label later measurements of an already flagged object; saved flags stay unchanged."""
    kept=[]
    for flag in sorted(items,key=lambda f:(f.get('created_at',f['updated_at']),f['id'])):
        track=(flag.get('result') or {}).get('track')
        if flag['decision'] not in {'keep','unsure'} or not track:continue
        twin=next((k for k in kept if k['packet_id']==flag['packet_id'] and same_track(k['result']['track'],track)),None)
        if twin:flag['duplicate_of']=twin['id']
        else:kept.append(flag)
    return items


def present(path,flag):
    track=(flag.get('result') or {}).get('track')
    if not track:return flag
    from .previews import measured_positions
    work=device.packet(path,flag['packet_id'])
    shown=calibration.calibrate(path,work,identification.resolve(track))
    return {**flag,'result':{**flag['result'],'track':shown},'measured_marks':measured_positions(work,track['observations'])}


def listing(manager, owner):
    return sorted(mark_duplicates([present(f.parents[3],read_json(f)) for f in manager.directory(owner).glob('*/device/*/findings/*.json')]),key=lambda f:f['updated_at'],reverse=True)


def save(manager,path,packet_id,marks,decision,observer_code,reviewer_id,excluded_frames=None,reanalyze=False,target=None):
    if reviewer_id!=path.parent.name or not re.fullmatch('[A-Z0-9]{1,10}',observer_code):
        raise ArchiveError('A valid authenticated observer code is required')
    work=device.packet(path,packet_id)
    if not 2<=len(marks)<=8 or len({m['index'] for m in marks})!=len(marks): raise ArchiveError('Mark the object in two different frames')
    if any(not 0<=m['index']<len(work['rows']) or not all(math.isfinite(m[k]) and 0<=m[k]<=1 for k in ('x','y')) for m in marks):
        raise ArchiveError('Mark positions inside the supplied frames')
    marks=sorted(marks,key=lambda m:m['index'])
    identity=digest([packet_id,marks,reviewer_id])[:20];file=directory(path,packet_id)/f'{identity}.json'
    old=read_json(file);stamp=now()
    if not old:
        # Marking the same moving object again revises its flag instead of adding a twin.
        twin=next((f for f in flags(path,packet_id) if f.get('reviewer_id')==reviewer_id and near(work,marks,_path(work,f))),None)
        if twin:
            identity,marks,old,excluded_frames,reanalyze=twin['id'],twin['marks'],twin,None,False
            file=directory(path,packet_id)/f'{identity}.json'
    excluded=sorted(set(excluded_frames if excluded_frames is not None else (old or {}).get('excluded_frames',[])))
    if any(type(i) is not int or not 0<=i<len(work['rows']) for i in excluded) or len(work['rows'])-len(excluded)<4:
        raise ArchiveError('Keep at least four valid frames for measurement')
    recompute=bool(old and (excluded!=old.get('excluded_frames',[]) or reanalyze))
    if recompute:
        # Preserve each previous outcome and revoke only this observer's old vote.
        atomic_json(file.parent/identity/'analyses'/f"{old.get('analysis_revision',0)}.json",old)
        if old.get('track_id'):
            record_review(manager,path,{**old,'decision':'unreviewed'},old['track_id'])
            aggregate=read_json(path/'result.json',{})
            if aggregate:
                aggregate['tracks']=[t for t in aggregate.get('tracks',[]) if t['id']!=old['track_id']]
                atomic_json(path/'result.json',aggregate)
    if not old and len(list(file.parent.glob('*.json')))>=100: raise ArchiveError('This field already has 100 saved flags; review those before adding more')
    value={**(old or {}),'id':identity,'job_id':path.name,'packet_id':packet_id,'search':work['search'],'marks':marks,
           'decision':decision,'observer_code':observer_code,'reviewer_id':reviewer_id,'updated_at':stamp,
           'created_at':(old or {}).get('created_at',stamp),'state':(old or {}).get('state','pending'),
           'method_sha256':file_hash(Path(__file__).with_name('manual_pixels.py')),
           'excluded_frames':excluded,'analysis_revision':(old or {}).get('analysis_revision',0)+int(recompute),
           **({'target':str(target)[:40]} if target else {})}
    if recompute:
        for key in ('result','submission_sha256','track_id','measured_marks'):value.pop(key,None)
        value['state']='pending'
    if old and old['decision']!=decision:
        value['history']=[*old.get('history',[]),{k:old[k] for k in ('decision','observer_code','updated_at')}]
    atomic_json(file,value)  # The human report survives analysis errors and lease expiry.
    if old and not recompute and old.get('track_id') and any(t['id']==old['track_id'] for t in (manager.get(path.parent.name,path.name).get('result') or {}).get('tracks',[])):
        record_review(manager,path,value,old['track_id']);atomic_json(file,value)
    return present(path,value)


def pending(path, packet_id):
    return any(f.get('decision') in {'keep','unsure'} and f.get('state') in {'pending','needs_review','failed'} for f in [read_json(p) for p in directory(path,packet_id).glob('*.json')])


def complete(manager,path,packet_id,identity,submission):
    flag=get(path,packet_id,identity);work=device.packet(path,packet_id)
    if flag['decision'] not in {'keep','unsure'}: raise ArchiveError('This flag is no longer accepted for analysis')
    if submission.get('analysis_revision',0)!=flag.get('analysis_revision',0):raise ArchiveError('Frame selection changed; discard the older measurement')
    fingerprint=digest(submission)
    if flag.get('submission_sha256') and flag['state']=='ready':
        if flag['submission_sha256']!=fingerprint:raise ArchiveError('A different measurement was already saved for this flag')
        return present(path,flag)
    if submission.get('packet_sha256')!=work['sha256'] or submission.get('method_sha256')!=file_hash(Path(__file__).with_name('manual_pixels.py')):
        raise ArchiveError('Analysis version or source changed; retry the saved flag')
    result=submission.get('result',{});track=result.get('track');stamp=now()
    images=result.get('images',{})
    if track:
        obs=track.get('observations',[]);rows={r['obs_id']:r for i,r in enumerate(work['rows']) if i not in flag.get('excluded_frames',[])}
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
        track={k:v for k,v in track.items() if k not in {'review','images','followup','shared_review','shared_id','catalog_status','catalog_id','catalog_name','known_object_check'}}
        if flag.get('target'): track['target']=flag['target']
        track.update(identification.classify(obs,catalogs,flag.get('target')));track['id']=digest([identity,obs])[:20]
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
        twin=next((f for f in flags(path,packet_id) if f['id']!=identity and f.get('decision') in {'keep','unsure'}
                   and (f.get('result') or {}).get('track') and same_track(f['result']['track'],track)),None)
        aggregate=read_json(path/'result.json') or {'tracks':[],'fields':[],'detections':0,'source':{},'coordinate_frame':'ICRS','time_scale':'UTC','observatory':{'mpc_code':'W84'}}
        if not twin and not any(t['id']==track['id'] for t in aggregate['tracks']):
            aggregate['tracks'].append({**track,'human_flag':identity,'search_field':work['search']})
        atomic_json(path/'result.json',aggregate)
        can_review=not twin  # One object keeps one review and one shared candidate.
        if can_review and track['catalog_status']=='unmatched':can_review=share(manager,path,track)
        if can_review:record_review(manager,path,flag,track['id'])
        result={**result,'track':track,'source_files':sources,'validation':'Source/time/catalog validation; device astrometry is not independently replicated.'}
    result={k:v for k,v in result.items() if k!='images'}
    value={**flag,'state':'ready' if track else 'needs_review','result':result,'updated_at':stamp,'execution':'browser','submission_sha256':fingerprint}
    if track: value['track_id']=track['id']
    atomic_json(directory(path,packet_id)/f'{identity}.json',value)
    return present(path,value)
