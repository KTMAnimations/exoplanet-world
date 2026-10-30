"""Independent accounts must coordinate work without sharing private workspaces."""
import copy
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4
import sys
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.asteroids import device, fields, survey
from app.asteroids.archive import ArchiveError
from app.asteroids.manager import AsteroidManager
from app.asteroids.shared import field_key
from app.rubin.storage import atomic_json, read_json
from test_asteroid_device import prepared


def account(manager):
    owner = str(uuid4()); job = manager.create(owner, survey=True, execution='browser')
    return owner, job['id'], manager.directory(owner, job['id'])


def registry(manager):
    return read_json(manager.shared.root/'registry.json')


def setup_inventory(manager, count=4):
    with manager.shared.transaction() as state:
        state['imported'] = True
        state['inventory'] = {'inventory_cursor': {'all': '2024-01-01T00:00:00'}}
        for i in range(count): manager.shared._field(state, {'date': '2024-03-04', 'ra': 150.+i, 'dec': 3.})


def test_accounts_get_different_fields_and_restart_remembers_leases(tmp_path, monkeypatch):
    m=AsteroidManager(root=tmp_path);m.thread=Mock();a=account(m);b=account(m);setup_inventory(m)
    monkeypatch.setattr(survey,'plan',lambda *a,**k:pytest.fail('Existing queue was replanned'))
    with ThreadPoolExecutor(2) as pool:
        first,second=list(pool.map(lambda p:m.shared.allocate(p,lambda:None),[a[2],b[2]]))
    assert first[0]!=second[0]
    restart=AsteroidManager(root=tmp_path)
    third=restart.shared.allocate(account(m)[2],lambda:None)
    assert third[0] not in [first[0],second[0]]
    assert len([f for f in registry(m)['fields'].values() if f.get('lease')])==3


def _process_claim(root,path,queue):
    manager=AsteroidManager(root=Path(root))
    queue.put(manager.shared.allocate(Path(path),lambda:None)[1]['key'])


def test_os_lock_serializes_separate_api_processes(tmp_path):
    m=AsteroidManager(root=tmp_path);m.thread=Mock();setup_inventory(m)
    paths=[account(m)[2] for _ in range(2)]
    ctx=get_context('spawn');queue=ctx.Queue()
    processes=[ctx.Process(target=_process_claim,args=(str(tmp_path),str(p),queue)) for p in paths]
    for p in processes:p.start()
    keys=[queue.get(timeout=20) for _ in processes]
    for p in processes:p.join(20);assert p.exitcode==0
    assert len(set(keys))==2


def test_expired_owner_is_fenced_and_heartbeat_renews(tmp_path):
    m=AsteroidManager(root=tmp_path);m.thread=Mock();a=account(m);b=account(m);setup_inventory(m,1)
    search,claim=m.shared.allocate(a[2],lambda:None)
    atomic_json(a[2]/'device-work.json',{'target':{'kind':'survey'},'id':'a'})
    with m.shared.transaction() as state:state['fields'][claim['key']]['lease']['expires']+=30
    m.shared.heartbeat(a[2]);assert m.shared.validate(a[2],claim)
    with m.shared.transaction() as state:state['fields'][claim['key']]['lease']['expires']=0
    other=m.shared.allocate(b[2],lambda:None)
    assert other[0]==search and other[1]['token']!=claim['token']
    with pytest.raises(ArchiveError,match='expired'):m.shared.validate(a[2],claim)
    with pytest.raises(ArchiveError,match='expired'):m.shared.heartbeat(a[2])


def test_viewed_field_returns_to_pool_without_negative_result(tmp_path):
    m=AsteroidManager(root=tmp_path);m.thread=Mock();a=account(m);b=account(m);setup_inventory(m,2)
    first=m.shared.allocate(a[2],lambda:None)
    m.shared.release(a[2],viewed=True)
    next_for_a=m.shared.allocate(a[2],lambda:None)
    next_for_b=m.shared.allocate(b[2],lambda:None)
    assert next_for_a[0]!=first[0] and next_for_b[0]==first[0]
    assert not registry(m)['fields'][first[1]['key']].get('complete')


def test_skip_action_releases_to_another_account_and_fences_late_device_result(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    work=read_json(path/'device-work.json');claim=m.shared.adopt(path,work)
    work['shared_claim']=claim
    atomic_json(path/'device-work.json',work);atomic_json(path/'device'/identity/'packet.json',work)
    other=account(m)
    m.action(owner,job,'next')
    entry=registry(m)['fields'][claim['key']]
    assert entry['lease'] is None and not entry.get('complete') and entry['viewed_by']==[owner]
    allocated=m.shared.allocate(other[2],lambda:None)
    assert allocated[0]==work['search'] and allocated[1]['token']!=claim['token']
    with pytest.raises(ArchiveError):device.commit(m,path,identity,submission)
    record=m.get(owner,job)
    assert record['survey']['skipped']==1 and record['survey']['searched']==0 and record['result'] is None
    assert not registry(m)['fields'][claim['key']].get('complete')


def test_second_review_reuses_saved_frames_hides_votes_and_stops_after_two(tmp_path, monkeypatch):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    device.commit(m,path,identity,submission)
    first=m.review(owner,job,'c'*20,'keep',observer_code='FIRST',reviewer_id=owner)
    other,other_job,other_path=account(m)
    monkeypatch.setattr(fields,'metadata',lambda *a,**k:pytest.fail('Review fetched archive metadata'))
    monkeypatch.setattr(fields,'fetch',lambda *a,**k:pytest.fail('Review downloaded FITS'))
    m.action(other,other_job,'load',stream=True);m._run(other_path)
    record=m.get(other,other_job);assert record['state']=='ready' and not record['device_work']
    track=record['result']['tracks'][0]
    assert track['shared_review']['role']=='independent' and 'reviews' not in track['shared_review']
    assert not track.get('review') and not track.get('followup')
    assert (other_path/track['id']/'frame-0.png').read_bytes()==(path/('c'*20)/'frame-0.png').read_bytes()
    m.review(other,other_job,track['id'],'artifact',observer_code='SECOND',reviewer_id=other)
    first_view=m.get(owner,job)['result']['tracks'][0]
    assert first_view['shared_review']['state']=='disagreement'
    assert {r['observer_code'] for r in first_view['shared_review']['reviews']}=={'FIRST','SECOND'}
    assert first_view['review']==first
    with m.shared.transaction() as state:assert not m.shared._assign_review(state,account(m)[2])
    # Retrying a save is idempotent; undo and revision retain attribution.
    m.review(other,other_job,track['id'],'unreviewed',observer_code='SECOND',reviewer_id=other)
    assert 'reviews' not in m.get(other,other_job)['result']['tracks'][0]['shared_review']
    m.review(other,other_job,track['id'],'keep',observer_code='SECOND',reviewer_id=other)
    assert m.get(owner,job)['result']['tracks'][0]['shared_review']['state']=='agreement'
    assert len(registry(m)['candidates'])==1


def test_completed_field_and_overlapping_candidate_are_not_recomputed(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path);device.commit(m,path,identity,submission)
    with m.shared.transaction() as state:
        c=next(iter(state['candidates'].values()))
        track=copy.deepcopy(c['track']);track['id']='d'*20
        for obs in track['observations']:obs['ra']+=.1/3600
        duplicate=m.shared._candidate(state,path,track,path/('c'*20))
        assert duplicate['id']==c['id'] and len(state['candidates'])==1
        assert state['fields'][field_key(read_json(path/'device-work.json')['search'])]['complete']
    # An unfinished third account cannot overwrite a completed field.
    other=account(m)
    with pytest.raises(ArchiveError,match='completed'):m.shared.adopt(other[2],read_json(path/'device-work.json'))


def test_followup_has_one_device_owner_and_reuses_progress(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path);device.commit(m,path,identity,submission)
    m.review(owner,job,'c'*20,'keep',observer_code='FIRST',reviewer_id=owner)
    assert m.shared.followup(path,'c'*20)
    token=m.shared.followup_token(path,'c'*20)
    other,job2,path2=account(m);m.shared.allocate(path2,lambda:None)
    track=m.get(other,job2)['result']['tracks'][0]['id']
    m.review(other,job2,track,'keep',observer_code='SECOND',reviewer_id=other)
    assert not m.shared.followup(path2,track)
    assert m.get(other,job2)['result']['tracks'][0]['followup']['state']=='shared'
    local=read_json(path/('c'*20)/'followup.json');local.update(state='ready',cursor=len(local['fields']))
    atomic_json(path/('c'*20)/'followup.json',local);m.shared.publish_followup(path,'c'*20)
    assert not m.shared.followup(path2,track)
    assert read_json(path2/track/'followup.json')['state']=='ready'
    assert m.get(other,job2)['result']['tracks'][0]['followup']['state']=='ready'
    with pytest.raises(ArchiveError):m.shared.validate_followup(path,'c'*20,token)


def test_registry_recovery_preserves_prior_evidence_and_review_history(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path);device.commit(m,path,identity,submission)
    m.review(owner,job,'c'*20,'artifact',observer_code='FIRST',reviewer_id=owner)
    m.review(owner,job,'c'*20,'unsure',observer_code='FIRST',reviewer_id=owner)
    original=(path/'reviews.json').read_bytes()
    (m.shared.root/'registry.json').unlink()  # Simulate an interrupted first index publish.
    restart=AsteroidManager(root=tmp_path);restart.shared.bootstrap()
    assert (path/'reviews.json').read_bytes()==original
    c=next(iter(registry(restart)['candidates'].values()))
    assert c['reviews'][owner]['decision']=='unsure' and len(c['reviews'][owner]['history'])==1
    assert next(iter(registry(restart)['fields'].values()))['complete']


def test_late_device_submission_cannot_overwrite_reassigned_work(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    work=read_json(path/'device-work.json');claim=m.shared.adopt(path,work)
    work['shared_claim']=claim
    atomic_json(path/'device-work.json',work);atomic_json(path/'device'/identity/'packet.json',work)
    with m.shared.transaction() as state:state['fields'][claim['key']]['lease']['expires']=0
    other=account(m);assert m.shared.allocate(other[2],lambda:None)[1]['key']==claim['key']
    with pytest.raises(ArchiveError,match='expired'):device.commit(m,path,identity,submission)
    assert read_json(path/'result.json') is None and not registry(m)['candidates']


def test_same_observer_cannot_supply_two_independent_votes(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path);device.commit(m,path,identity,submission)
    m.review(owner,job,'c'*20,'artifact',observer_code='SAME',reviewer_id=owner)
    other,job2,path2=account(m);m.shared.allocate(path2,lambda:None)
    track=m.get(other,job2)['result']['tracks'][0]['id']
    with pytest.raises(ArchiveError,match='observer code'):m.review(other,job2,track,'artifact',observer_code='SAME',reviewer_id=other)
    assert len(next(iter(registry(m)['candidates'].values()))['reviews'])==1


def test_shared_evidence_survives_origin_workspace_removal(tmp_path):
    from app.rubin.storage import file_hash
    m,owner,job,path,identity,submission=prepared(tmp_path)
    data=path/'public-source.fits.gz';data.write_bytes(b'public-source-control')
    work=read_json(path/'device-work.json');work['files']=[{'stored_path':data.name,'stored_sha256':file_hash(data)}]
    atomic_json(path/'device-work.json',work);atomic_json(path/'device'/identity/'packet.json',work)
    device.commit(m,path,identity,submission)
    m.review(owner,job,'c'*20,'artifact',observer_code='FIRST',reviewer_id=owner)
    retained=read_json(m.shared.root/'fields'/field_key(work['search'])/'result.json')
    stored=m.shared.root/retained['source_files'][0]['stored_path']
    assert stored.stat().st_ino==data.stat().st_ino
    m.delete(owner,job);assert stored.read_bytes()==b'public-source-control'
    other,job2,path2=account(m);m.shared.allocate(path2,lambda:None)
    assert m.get(other,job2)['result']['tracks'][0]['images']['state']=='ready'


def test_allocation_recovers_completed_commit_before_reassigning(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    work=read_json(path/'device-work.json');claim=m.shared.adopt(path,work);work['shared_claim']=claim
    atomic_json(path/'device-work.json',work);atomic_json(path/'device'/identity/'packet.json',work)
    before=registry(m)
    device.commit(m,path,identity,submission)
    atomic_json(m.shared.root/'registry.json',before)  # Crash before global transaction publish.
    other,job2,path2=account(m)
    assert m.shared.allocate(path2,lambda:None) is None  # Gets saved review, not pixel work.
    assert registry(m)['fields'][claim['key']]['complete']
    assert m.get(other,job2)['result']['tracks'][0]['images']['state']=='ready'


def test_review_refills_saved_candidates_for_automatic_next(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path);device.commit(m,path,identity,submission)
    with m.shared.transaction() as state:
        original=next(iter(state['candidates'].values()))
        track=copy.deepcopy(original['track']);track['id']='d'*20
        for o in track['observations']:o['ra']+=.01
        second=m.shared._candidate(state,path,track,path/('c'*20))
        # This evidence came from a different account's field.
        second['origins']=[]
    m.review(owner,job,'c'*20,'artifact',observer_code='FIRST',reviewer_id=owner)
    tracks=m.get(owner,job)['result']['tracks']
    assert len(tracks)==2 and tracks[1]['shared_id']==second['id'] and not tracks[1].get('review')
    assert tracks[1]['images']['state']=='ready' and not m.get(owner,job)['device_work']


def test_discovery_load_continues_with_unreviewed_candidates_saved(tmp_path,monkeypatch):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    device.commit(m,path,identity,submission)
    original=m.get(owner,job)['result']['tracks'][0]
    search={'date':'2024-03-05','ra':151.,'dec':3.}
    with m.shared.transaction() as state:m.shared._field(state,search)
    rows=[{'obs_id':str(i),'access_url':f'image{i}','mask_url':f'mask{i}'} for i in range(4)]
    monkeypatch.setattr(fields,'metadata',lambda *a:(rows,{}))
    m.action(owner,job,'load',stream=True,discovery=True);m._run(path)
    record=m.get(owner,job)
    assert record['device_work']['search']==search
    assert record['device_work']['target']['index']==1
    assert record['result']['tracks'][0]['id']==original['id']
    assert record['result']['tracks'][0]['images']['state']=='ready'
    assert not record['result']['tracks'][0].get('review') and not (path/'reviews.json').exists()


def test_saved_candidate_survives_idle_lease_and_can_be_reviewed_later(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path);device.commit(m,path,identity,submission)
    with m.shared.transaction() as state:
        c=next(iter(state['candidates'].values()));c['assignments'][owner]['expires']=0
    track=m.get(owner,job)['result']['tracks'][0]
    assert track['shared_review']['available'] and track['images']['state']=='ready'
    assert 'reviews' not in track['shared_review']
    m.review(owner,job,track['id'],'artifact',observer_code='LATER',reviewer_id=owner)
    assert m.get(owner,job)['result']['tracks'][0]['review']['decision']=='artifact'


def test_continuous_discovery_supplies_independent_reviews_without_stopping_fields(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path);device.commit(m,path,identity,submission)
    m.review(owner,job,'c'*20,'artifact',observer_code='FIRST',reviewer_id=owner)
    other,other_job,other_path=account(m)
    search={'date':'2024-03-05','ra':151.,'dec':3.}
    with m.shared.transaction() as state:m.shared._field(state,search)
    allocation=m.shared.allocate(other_path,lambda:None,reviews=False)
    assert allocation[0]==search
    track=m.get(other,other_job)['result']['tracks'][0]
    assert track['images']['state']=='ready' and not track.get('review')
    assert track['shared_review']['role']=='independent' and track['shared_review']['available']
    assert 'reviews' not in track['shared_review']
    assert m.shared.validate(other_path,allocation[1])


def test_saved_candidate_does_not_displace_other_reviewers_after_lease_expires(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path);device.commit(m,path,identity,submission)
    with m.shared.transaction() as state:
        c=next(iter(state['candidates'].values()));c['assignments'][owner]['expires']=0
    for code in ['SECOND','THIRD']:
        other,other_job,other_path=account(m)
        assert m.shared.allocate(other_path,lambda:None) is None
        track=m.get(other,other_job)['result']['tracks'][0]
        m.review(other,other_job,track['id'],'artifact',observer_code=code,reviewer_id=other)
    track=m.get(owner,job)['result']['tracks'][0]
    assert track['images']['state']=='ready' and not track['shared_review']['available']
    assert 'reviews' not in track['shared_review']
    with pytest.raises(ArchiveError,match='already assigned or reviewed'):
        m.review(owner,job,track['id'],'keep',observer_code='FIRST',reviewer_id=owner)


def test_visual_review_reuses_completed_public_fields_without_claiming_new_science(tmp_path,monkeypatch):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    work=read_json(path/'device'/identity/'packet.json');work['selection']={}
    for i,row in enumerate(work['rows']):row.update(access_url=f'image{i}',mask_url=f'mask{i}')
    atomic_json(path/'device'/identity/'packet.json',work);atomic_json(path/'device-work.json',work)
    device.commit(m,path,identity,submission)
    other,other_job,other_path=account(m)
    with m.shared.transaction() as state:m.shared._field(state,{'date':'2024-03-05','ra':151.,'dec':3.})
    monkeypatch.setattr(fields,'metadata',lambda *a:pytest.fail('Cached visual field queried the archive'))
    m.action(other,other_job,'load',stream=True,discovery=True,visual=True);m._run(other_path)
    record=m.get(other,other_job);packet=record['device_work']
    assert packet['search']==work['search'] and packet['rows']==work['rows']
    assert record['survey']['searched']==0 and read_json(other_path/'fields'/'0000'/'result.json')['tracks']
    m.action(other,other_job,'next')
    assert registry(m)['fields'][field_key(work['search'])]['complete']
    assert other in registry(m)['fields'][field_key(work['search'])]['viewed_by']
    third=account(m)
    assert m.shared.allocate(third[2],lambda:None,reviews=False,visual=True)[0]==work['search']


def test_shared_public_image_cache_uses_checksums_and_never_private_workspace_paths(tmp_path):
    from app.rubin.storage import file_hash
    m=AsteroidManager(root=tmp_path);m.thread=Mock();search={'date':'2024-03-04','ra':150.,'dec':3.}
    source=m.shared.root/'fields'/'cached.fits.gz';source.parent.mkdir(parents=True);source.write_bytes(b'public image')
    record={'archive_url':'public-archive','stored_path':str(source.relative_to(m.shared.root)),'stored_sha256':file_hash(source)}
    atomic_json(m.shared.root/'fields'/field_key(search)/'result.json',{'source_files':[record]})
    assert m.shared.cached_source(search,'public-archive')[0]==source
    source.write_bytes(b'corrupted');assert m.shared.cached_source(search,'public-archive') is None
