from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pytest
from app.asteroids import findings, objects, runs, device
from app.asteroids.archive import ArchiveError
from test_asteroid_runs import ready
from test_asteroid_shared import account

MARKS=[{'index':0,'x':.4,'y':.5},{'index':3,'x':.6,'y':.5}]


CLOCK=iter(range(1,10_000))


def measured(m,path,packet,owner,decision,marks,track,code,monkeypatch,status='unmatched',catalog_id=None,name=None):
    # Each flag gets a later creation second, so "first measurement" is deterministic.
    def tick():
        n=next(CLOCK);return f'2026-11-02T{n//3600:02d}:{n//60%60:02d}:{n%60:02d}Z'
    monkeypatch.setattr(findings,'now',tick)
    monkeypatch.setattr(findings.identification,'classify',lambda *a:{'catalog_status':status,'catalog_id':catalog_id,'catalog_name':name,'known_object_check':{'state':'complete','matches':[],'identities':[],'summary':'test'}})
    monkeypatch.setattr(findings.identification,'resolve',lambda track:track)  # Saved identities stand in for the catalog evidence here.
    flag=findings.save(m,path,packet,marks,decision,code,owner)
    return findings.complete(m,path,packet,flag['id'],{'packet_sha256':device.packet(path,packet)['sha256'],'method_sha256':flag['method_sha256'],'analysis_revision':0,
        'result':{'track':track,'images':{'manifest':{'frames':[{'index':i,'width':320} for i in range(4)]},'frames':track_frames()}}})


def observations(rows,offset=0.,**extra):
    from astropy.time import Time
    return [{'id':str(i),'exposure':r['obs_id'],'mjd_utc':float(Time(r['date_obs'],scale='utc').mjd)+30/86400,'ra':150.+i*.001+offset,'dec':3.,'uncertainty_arcsec':.3,'date_utc':r['date_obs'],'exptime':60.,**extra} for i,r in enumerate(rows)]


def track_frames():
    import base64,io
    from PIL import Image
    image=io.BytesIO();Image.new('L',(320,320)).save(image,format='PNG')
    return [base64.b64encode(image.getvalue()).decode()]*4


def test_objects_merge_known_asteroids_across_reviewers_and_keep_other_accounts_private(tmp_path,monkeypatch):
    m,owner,job,path,packet,work=ready(tmp_path)
    track=lambda offset:{'id':'c'*20,'observations':observations(work['rows'],offset,snr=40.,flux=900.)}
    first=measured(m,path,packet,owner,'keep',MARKS,track(0),'FIRST',monkeypatch,'catalog_match','250837','(250837) 2005 UW143')
    key=runs.register(m,path,work)
    other,_,_=account(m);opened=runs.open_run(m,other,key);otherpath=m.directory(other,opened['job_id'])
    measured(m,otherpath,opened['packet_id'],other,'unsure',MARKS,track(0),'SECOND',monkeypatch,'catalog_match','250837','(250837) 2005 UW143')
    measured(m,otherpath,opened['packet_id'],other,'keep',[{'index':0,'x':.2,'y':.2},{'index':3,'x':.3,'y':.2}],{**track(.05),'id':'d'*20},'SECOND',monkeypatch)
    mine=objects.listing(m,owner)
    assert [o['key'][:6] for o in mine]==['track-','known-'] and mine[1]['key']=='known-250837'
    known=mine[1]
    assert known['name']=='(250837) 2005 UW143' and known['status']=='known' and known['observers']==['FIRST','SECOND']
    assert known['votes']=={'keep':1,'unsure':1,'artifact':0} and known['mine'] and known['finding_id']==first['id'] and known['runs']==[key]
    assert mine[0]['status']=='unidentified' and not mine[0]['mine'] and mine[0]['finding_id'] is None
    theirs=objects.listing(m,other)
    assert not next(o for o in theirs if o['key']=='known-250837')['finding_id']==first['id']
    assert all(secret not in str(theirs) for secret in (owner,job,first['id']))
    detail=objects.detail(m,other,'known-250837')
    by_code={member['observer_code']:member for member in detail['members']}
    assert sorted(by_code)==['FIRST','SECOND']
    assert 'finding_id' not in by_code['FIRST'] and by_code['SECOND']['finding_id']
    assert len(by_code['FIRST']['observations'])==4 and by_code['FIRST']['summary']=='test'
    assert len(by_code['FIRST']['marks'])==4 and all(set(mark)=={'index','x','y'} for mark in by_code['FIRST']['marks'])
    with pytest.raises(ArchiveError):objects.detail(m,owner,'known-unknown')
    with pytest.raises(ArchiveError):objects.detail(m,owner,'../known-250837')


def test_pending_and_rejected_flags_do_not_become_objects_for_other_people(tmp_path,monkeypatch):
    m,owner,job,path,packet,work=ready(tmp_path)
    pending=findings.save(m,path,packet,MARKS,'keep','FIRST',owner)
    key=runs.register(m,path,work)
    other,_,_=account(m);opened=runs.open_run(m,other,key);otherpath=m.directory(other,opened['job_id'])
    track={'id':'e'*20,'observations':observations(work['rows'],.05)}
    rejected=[{'index':0,'x':.7,'y':.7},{'index':3,'x':.8,'y':.7}]
    measured(m,otherpath,opened['packet_id'],other,'keep',rejected,track,'SECOND',monkeypatch)
    findings.save(m,otherpath,opened['packet_id'],rejected,'artifact','SECOND',other)
    assert [o['key'] for o in objects.listing(m,owner)]==['flag-'+pending['id']]
    assert objects.listing(m,other)==[]
