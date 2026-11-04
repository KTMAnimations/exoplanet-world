"""Stable, shared public-image runs with separate per-observer workspaces."""
import copy
import re
import shutil
from uuid import UUID, uuid5
from .archive import ArchiveError
from ..rubin.storage import atomic_json, read_json, digest, file_hash, now


def identity(work):
    return digest([work['search'],[(r['obs_id'],r.get('date_obs')) for r in work['rows']],[f['archive_url'] for f in work['files']]])[:32]


def folder(manager, run):
    if not re.fullmatch('[a-f0-9]{32}',run):raise ArchiveError('Run not found')
    return manager.shared.root/'runs'/run


def retain(source,target,checksum):
    if target.exists():return
    if source.is_symlink() or not source.is_file() or file_hash(source)!=checksum:raise ArchiveError('Run source checksum mismatch')
    target.parent.mkdir(parents=True,exist_ok=True)
    try:target.hardlink_to(source)
    except OSError:shutil.copyfile(source,target)


def register(manager,path,work):
    if work['target']['kind']=='followup':return None
    key=identity(work);directory=folder(manager,key)
    if (directory/'run.json').exists():return key
    saved=[read_json(path/'device'/work['id']/f'file-{i}.json') if work.get('lazy_sources') else f for i,f in enumerate(work['files'])]
    images=[i for i,f in enumerate(work['files']) if f['kind']=='image']
    if len(images)<2 or any(not saved[i] or not (path/saved[i]['stored_path']).is_file() for i in images):return None
    public=[]
    for i,record in enumerate(saved):
        if not record or not (path/record['stored_path']).is_file():continue
        source=(path/record['stored_path']).resolve()
        if not source.is_relative_to(path.resolve()):raise ArchiveError('Run source is outside its workspace')
        target=directory/'sources'/(record['stored_sha256']+'.fits.gz');retain(source,target,record['stored_sha256'])
        public.append({**record,'slot':i,'stored_path':str(target.relative_to(directory))})
    clean={k:copy.deepcopy(work[k]) for k in ('search','rows','selection','files','implementation_sha256')}
    clean['files']=[{k:f[k] for k in ('row','kind','archive_url')} for f in work['files']]
    atomic_json(directory/'run.json',{'id':key,'created_at':work.get('prepared_at',now()),'packet':clean,'sources':public})
    return key


def packets(manager,owner=None):
    base=manager.directory(owner) if owner else manager.root
    # Automatic contributor workspaces hold many machine-searched fields and no
    # human decisions, so runs never enumerate them.
    for job in base.glob('*/job.json' if owner else '*/*/job.json'):
        if (read_json(job) or {}).get('autonomous'):continue
        for file in job.parent.glob('device/*/packet.json'):
            work=read_json(file)
            if work and work['target']['kind']!='followup':yield file.parents[2],work


def decisions(path,work):
    from .findings import mark_duplicates
    saved=[read_json(p) for p in (path/'device'/work['id']/'findings').glob('*.json')]
    return [f for f in mark_duplicates([f for f in saved if f])
            if f.get('decision') in {'keep','artifact','unsure'} and not f.get('duplicate_of')]


def moving(flags):
    """Objects anyone marked Yes; reviewers' measurements of one object count once."""
    from .findings import same_track
    tracks,count=[],0
    for flag in sorted(flags,key=lambda f:(f.get('created_at',f['updated_at']),f['id'])):
        if flag['decision']!='keep':continue
        track=(flag.get('result') or {}).get('track')
        if track:
            if any(same_track(t,track) for t in tracks):continue
            tracks.append(track)
        count+=1
    return count


def listing(manager,owner):
    # Retaining images is separate from history. Only explicit, still-active
    # human decisions qualify; visits and automatic checks never do.
    own={};decided={};everyone={}
    with manager.lock:
        for path,work in packets(manager):
            try:register(manager,path,work)
            except (OSError,ArchiveError):continue
            active=decisions(path,work)
            if not active:continue
            key=identity(work);stamp=max(f['updated_at'] for f in active)
            decided[key]=max(decided.get(key,''),stamp)
            everyone.setdefault(key,[]).extend(active)
            if path.parent.name==owner:own.setdefault(key,[]).extend(active)
    items=[]
    for file in (manager.shared.root/'runs').glob('*/run.json'):
        run=read_json(file)
        if run['id'] not in decided:continue
        mine=own.get(run['id'],[]);work=run['packet']
        latest=max(mine,key=lambda f:(f['updated_at'],f['id'])) if mine else None
        items.append({'id':run['id'],'source':work.get('source','DECam'),'search':{k:work['search'][k] for k in ('date','ra','dec')},'frames':len(work['rows']),
                      'created_at':run['created_at'],'updated_at':latest['updated_at'] if latest else decided[run['id']],
                      'mine':bool(mine),'flags':len(mine),'objects':moving(everyone[run['id']]),'finding_id':latest['id'] if latest else None,
                      'decisions':{decision:sum(f['decision']==decision for f in mine) for decision in ('keep','artifact','unsure')}})
    return {'items':sorted(items,key=lambda r:(r['updated_at'],r['id']),reverse=True)}


def visit(manager,owner,key):
    file=manager.directory(owner)/'run-visits.json'
    atomic_json(file,{**read_json(file,{}),key:now()})


def open_run(manager,owner,key,finding_id=None):
    directory=folder(manager,key);run=read_json(directory/'run.json')
    if not run:
        listing(manager,owner);run=read_json(directory/'run.json')
    if not run:raise ArchiveError('Run not found')
    visit(manager,owner,key)
    matches=[(path,work) for path,work in packets(manager,owner) if identity(work)==key]
    if finding_id:
        if not re.fullmatch('[a-f0-9]{20}',finding_id):raise ArchiveError('Finding not found')
        matches=[(path,work) for path,work in matches if (path/'device'/work['id']/'findings'/f'{finding_id}.json').is_file()]
        if not matches:raise ArchiveError('Finding not found in this run')
    if matches:
        path,work=max(matches,key=lambda pair:max((f['updated_at'] for f in decisions(*pair)),default=''))
        return {'run_id':key,'job_id':path.name,'packet_id':work['id']}
    # One replay workspace holds many runs without consuming a survey allocation.
    job=str(uuid5(UUID(owner),'asteroid-public-runs-v1'));path=manager.directory(owner,job)
    if not (path/'job.json').exists():
        atomic_json(path/'job.json',{'id':job,'dataset':'public-run-reviews','mode':'images','execution':'browser','state':'ready','message':'Saved public images','created_at':now()})
    packet_id=digest([owner,key])[:20]
    work={**copy.deepcopy(run['packet']),'id':packet_id,'run_id':key,'target':{'kind':'field','index':0},'prepared_at':now(),'lazy_sources':True}
    work['sha256']=digest(work)
    for record in run['sources']:
        source=directory/record['stored_path'];target=path/'replays'/key/(record['stored_sha256']+'.fits.gz')
        retain(source,target,record['stored_sha256'])
        atomic_json(path/'device'/packet_id/f"file-{record['slot']}.json",{k:v for k,v in {**record,'stored_path':str(target.relative_to(path))}.items() if k!='slot'})
    atomic_json(path/'device'/packet_id/'packet.json',work)
    return {'run_id':key,'job_id':job,'packet_id':packet_id}
