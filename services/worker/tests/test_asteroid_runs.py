from pathlib import Path
import copy,shutil,sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pytest
from app.asteroids import runs,preliminary,device,findings
from app.asteroids.archive import ArchiveError
from app.rubin.storage import atomic_json,read_json,file_hash,digest
from test_asteroid_device import prepared
from test_asteroid_shared import account


def ready(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    work=device.packet(path,identity);work.update(selection={},prepared_at='2026-10-29T01:00:00Z',lazy_sources=True)
    work['files']=[]
    source=path/'source.fits.gz';source.write_bytes(b'public source bytes')
    for i,row in enumerate(work['rows']):
        row.update(date_obs='2024-03-04T00:00:00',access_url=f'https://example.invalid/image{i}',mask_url=f'https://example.invalid/mask{i}')
        for kind in ('image','mask'):
            slot=len(work['files']);item={'row':i,'kind':kind,'archive_url':f'https://example.invalid/{kind}{i}'};work['files'].append(item)
            atomic_json(path/'device'/identity/f'file-{slot}.json',{**item,'stored_path':source.name,'stored_sha256':file_hash(source),'bytes':source.stat().st_size,'receipt':{'sha256':file_hash(source)}})
    work.pop('sha256',None);work['sha256']=digest(work)
    atomic_json(path/'device'/identity/'packet.json',work)
    return m,owner,job,path,identity,work


def test_shared_runs_retain_public_pixels_and_do_not_publish_private_reviews(tmp_path):
    m,owner,job,path,packet,work=ready(tmp_path)
    marks=[{'index':0,'x':.4,'y':.5},{'index':3,'x':.6,'y':.5}]
    flag=findings.save(m,path,packet,marks,'keep','FIRST',owner)
    key=runs.register(m,path,work);assert key==runs.identity(work)
    other,_,_=account(m)
    result=runs.listing(m,other)
    assert len(result['items'])==1 and not result['items'][0]['mine'] and result['items'][0]['flags']==0
    assert result['items'][0]['objects']==1
    assert all(secret not in str(result) for secret in (owner,job,'FIRST',flag['id']))
    opened=runs.open_run(m,other,key);assert opened['job_id']!=job and opened['packet_id']!=packet
    otherpath=m.directory(other,opened['job_id']);otherwork=device.packet(otherpath,opened['packet_id'])
    assert runs.identity(otherwork)==key
    findings.save(m,otherpath,opened['packet_id'],marks,'unsure','SECOND',other)
    assert findings.get(path,packet,flag['id'])['decision']=='keep'
    assert runs.open_run(m,other,key)==opened
    assert runs.listing(m,owner)['items'][0]['flags']==1
    assert runs.listing(m,other)['items'][0]['objects']==1
    shutil.rmtree(path)
    third,_,_=account(m);replay=runs.open_run(m,third,key)
    assert device.asset(m.directory(third,replay['job_id']),replay['packet_id'],0).read_bytes()==b'public source bytes'
    with pytest.raises(ArchiveError):runs.open_run(m,third,'../'+key)


def test_moving_objects_count_each_object_once_across_reviewers():
    track=lambda dec:{'observations':[{'exposure':e,'ra':150.,'dec':dec+e*1e-4} for e in range(4)]}
    flag=lambda n,decision,result=None:{'id':str(n),'updated_at':f'2026-11-02T00:0{n}:00Z','decision':decision,'result':result}
    assert runs.moving([flag(1,'keep',{'track':track(3.)}),flag(2,'keep',{'track':track(3.)}),flag(3,'keep',{'track':track(3.1)}),
                        flag(4,'keep'),flag(5,'unsure',{'track':track(3.2)}),flag(6,'artifact')])==3


def test_preliminary_suggestions_do_not_vote_complete_or_advance_a_field(tmp_path):
    m,owner,job,path,packet,work=ready(tmp_path)
    before=(path/'job.json').read_bytes()
    assert preliminary.start(path,packet)['state']=='not_checked' and preliminary.pending(path,packet)
    marks=[{'index':i,'x':.3+i*.01,'y':.5} for i in range(4)]
    for tracks in ([{'marks':marks}],[]):
        result=preliminary.save(path,packet,{'packet_sha256':work['sha256'],'implementation_sha256':device.source_hashes(),'tracks':tracks})
        assert result['state']=='ready' and len(result['tracks'])==len(tracks)
        assert (path/'job.json').read_bytes()==before and not (path/'result.json').exists() and not (path/'reviews.json').exists()
    with pytest.raises(ArchiveError):preliminary.save(path,packet,{'packet_sha256':'0'*64,'implementation_sha256':device.source_hashes(),'tracks':[]})
    with pytest.raises(ArchiveError):preliminary.save(path,packet,{'packet_sha256':work['sha256'],'implementation_sha256':device.source_hashes(),'tracks':[{'marks':[{**m,'x':2} for m in marks]}]})


def test_historical_classification_revisions_keep_author_and_original_decisions(tmp_path):
    m,owner,job,path,packet,work=ready(tmp_path)
    marks=[{'index':0,'x':.4,'y':.5},{'index':3,'x':.6,'y':.5}]
    first=findings.save(m,path,packet,marks,'keep','FIRST',owner)
    second=findings.save(m,path,packet,marks,'artifact','FIRST',owner)
    third=findings.save(m,path,packet,marks,'unsure','FIRST',owner)
    assert first['id']==second['id']==third['id']
    assert [r['decision'] for r in third['history']]==['keep','artifact']
    assert third['observer_code']=='FIRST' and len(findings.listing(m,owner))==1


def test_history_requires_a_current_human_decision_not_images_visits_or_checks(tmp_path):
    m,owner,job,path,packet,work=ready(tmp_path)
    key=runs.register(m,path,work)
    runs.open_run(m,owner,key)
    assert runs.listing(m,owner)['items']==[]
    preliminary.save(path,packet,{'packet_sha256':work['sha256'],'implementation_sha256':device.source_hashes(),'tracks':[]})
    assert runs.listing(m,owner)['items']==[]
    marks=[{'index':0,'x':.4,'y':.5},{'index':3,'x':.6,'y':.5}]
    other,_,_=account(m)
    for decision in ('keep','artifact','unsure'):
        flag=findings.save(m,path,packet,marks,decision,'FIRST',owner)
        mine=runs.listing(m,owner)['items'][0]
        assert mine['mine'] and mine['flags']==1 and mine['decisions'][decision]==1
        assert mine['finding_id']==flag['id']
        shared=runs.listing(m,other)['items'][0]
        assert not shared['mine'] and not shared['finding_id'] and not any(shared['decisions'].values())
        assert mine['objects']==shared['objects']==(decision=='keep')
        runs.open_run(m,other,key)
        assert not runs.listing(m,other)['items'][0]['mine']
    before=runs.listing(m,owner)['items'][0]['updated_at']
    atomic_json(m.directory(owner)/'run-visits.json',{key:'2999-01-01T00:00:00Z'})
    assert runs.listing(m,owner)['items'][0]['updated_at']==before
    findings.save(m,path,packet,marks,'unreviewed','FIRST',owner)
    assert runs.listing(m,owner)['items']==runs.listing(m,other)['items']==[]
    assert runs.open_run(m,owner,key)['packet_id']==packet


def test_results_open_the_packet_with_the_saved_decision_and_preserve_object_selection(tmp_path):
    m,owner,job,path,packet,work=ready(tmp_path)
    key=runs.register(m,path,work)
    duplicate='d'*20;second=copy.deepcopy(work);second['id']=duplicate
    shutil.copytree(path/'device'/packet,path/'device'/duplicate)
    atomic_json(path/'device'/duplicate/'packet.json',second)
    marks=[{'index':0,'x':.4,'y':.5},{'index':3,'x':.6,'y':.5}]
    flag=findings.save(m,path,duplicate,marks,'keep','FIRST',owner)
    assert runs.open_run(m,owner,key)['packet_id']==duplicate
    first=findings.save(m,path,packet,marks,'unsure','FIRST',owner)
    assert runs.open_run(m,owner,key,flag['id'])['packet_id']==duplicate
    assert runs.open_run(m,owner,key,first['id'])['packet_id']==packet
    with pytest.raises(ArchiveError,match='Finding not found'):
        runs.open_run(m,owner,key,'0'*20)
    other,_,_=account(m)
    with pytest.raises(ArchiveError,match='Finding not found'):
        runs.open_run(m,other,key,flag['id'])
