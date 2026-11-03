from pathlib import Path
import sys
import xml.etree.ElementTree as ET
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pytest
from app.asteroids import ades, calibration, findings, reports, runs
from app.asteroids.archive import ArchiveError
from test_asteroid_objects import MARKS, measured, observations
from test_asteroid_runs import ready
from test_asteroid_shared import account

CARD={'astrometric_catalog':'Gaia DR2','photometric_catalog':'Pan-STARRS1','band':'VR','zero_point':31.347,'program':'2019A-0337','observer':'Trilling'}


class FakeResponse:
    def __init__(self,rows):self.rows=rows
    def raise_for_status(self):pass
    def json(self):return [{'ADES_DF':self.rows}]


def known_pair(tmp_path,monkeypatch,status='catalog_match',catalog_id='250837',name='(250837) 2005 UW143'):
    m,owner,job,path,packet,work=ready(tmp_path)
    monkeypatch.setattr(calibration,'image',lambda stored,checksum:CARD)
    track=lambda:{'id':'c'*20,'observations':observations(work['rows'],snr=40.,flux=900.)}
    first=measured(m,path,packet,owner,'keep',MARKS,track(),'FIRST',monkeypatch,status,catalog_id,name)
    key=runs.register(m,path,work)
    other,_,_=account(m);opened=runs.open_run(m,other,key);otherpath=m.directory(other,opened['job_id'])
    measured(m,otherpath,opened['packet_id'],other,'keep',MARKS,track(),'SECOND',monkeypatch,status,catalog_id,name)
    monkeypatch.setenv('EXOPLANET_WORLD_ASTEROID_ADMINS',owner)
    return m,owner,other,first


def status(m,owner,key):
    return next(i for i in reports.listing(m,owner)['items'] if i['key']==key)


def test_readiness_walks_to_a_batch_and_an_ades_file(tmp_path,monkeypatch):
    m,owner,other,first=known_pair(tmp_path,monkeypatch)
    key='known-250837'
    item=status(m,owner,key)
    assert item['reviews']=={'yes':2,'needed':2} and item['catalogs'] and item['magnitudes'] and item['status']=='needs_mpc_check'
    assert reports.listing(m,other)['admin'] is False and reports.listing(m,owner)['admin'] is True
    with pytest.raises(ArchiveError):reports.check(m,other,key)
    monkeypatch.setattr(reports.requests,'get',lambda *a,**k:FakeResponse([{'stn':'W84','obstime':'2013-03-15T04:50:22.702Z'},{'stn':'F51','obstime':'2024-03-04T00:00:30.000Z'}]))
    assert reports.check(m,owner,key)['state']=='clear'
    assert status(m,owner,key)['status']=='needs_names'
    with pytest.raises(ArchiveError):reports.save_measurer(m,owner,'K',True,'FIRST')
    with pytest.raises(ArchiveError):reports.save_measurer(m,owner,'J. Doe',False,'FIRST')
    reports.save_measurer(m,owner,'  K.   Vaid ',True,'FIRST')
    assert reports.listing(m,owner)['measurer']['name']=='J. Doe' and status(m,owner,key)['status']=='needs_approval'
    with pytest.raises(ArchiveError):reports.approve(m,other,key,True)
    with pytest.raises(ArchiveError):reports.create_batch(m,owner)
    reports.approve(m,owner,key,True)
    assert status(m,owner,key)['status']=='ready'
    batch=reports.create_batch(m,owner)
    assert batch['objects']==[key] and batch['observers']==['Trilling'] and batch['submitter']=='J. Doe'
    assert status(m,owner,key)['status']=='batch_draft' and status(m,other,key)['batch']['id']==batch['id']
    value,entries=reports.batch_entries(m,owner,batch['id'])
    root=ET.fromstring(ades.document(value,entries))
    context=root.find('obsBlock/obsContext')
    assert [child.tag for child in context]==['observatory','submitter','observers','measurers','telescope','software','comment']
    assert context.findtext('observatory/mpcCode')=='W84' and context.findtext('measurers/name')=='J. Doe' and context.findtext('observers/name')=='Trilling'
    optical=root.findall('obsBlock/obsData/optical')
    assert len(optical)==4 and [child.tag for child in optical[0]]==['permID','mode','stn','obsTime','ra','dec','rmsRA','rmsDec','astCat','mag','rmsMag','band','photCat','exp']
    assert optical[0].findtext('permID')=='250837' and optical[0].findtext('astCat')=='Gaia2' and optical[0].findtext('band')=='VR' and optical[0].findtext('photCat')=='PS1_DR1'
    assert optical[0].findtext('obsTime')=='2024-03-04T00:00:00.000Z' and optical[0].findtext('mag')==f"{31.347-2.5*__import__('math').log10(900):.2f}"
    with pytest.raises(ArchiveError):reports.update_batch(m,owner,batch['id'],'submitted')
    submitted=reports.update_batch(m,owner,batch['id'],'submitted',submission_id='2026-11-02T00:00:00.000_0000ABCD')
    assert submitted['state']=='submitted' and status(m,owner,key)['status']=='batch_submitted'
    with pytest.raises(ArchiveError):reports.update_batch(m,other,batch['id'],'accepted')
    assert reports.update_batch(m,owner,batch['id'],'accepted')['state']=='accepted'
    with pytest.raises(ArchiveError):reports.update_batch(m,owner,batch['id'],'reopen')
    with pytest.raises(ArchiveError):reports.batch(m,'../'+batch['id'])


def test_exposures_already_at_the_mpc_block_a_batch(tmp_path,monkeypatch):
    m,owner,other,first=known_pair(tmp_path,monkeypatch)
    monkeypatch.setattr(reports.requests,'get',lambda *a,**k:FakeResponse([{'stn':'W84','obstime':'2024-03-04T00:00:45.000Z'}]))
    record=reports.check(m,owner,'known-250837')
    assert record['state']=='reported' and record['matching_exposures']==4 and record['station_observations']==1  # every fixture frame shares one timestamp
    assert status(m,owner,'known-250837')['status']=='already_reported'
    def broken(*a,**k):raise reports.requests.ConnectionError()
    monkeypatch.setattr(reports.requests,'get',broken)
    assert reports.check(m,owner,'known-250837')['state']=='unavailable'
    assert status(m,owner,'known-250837')['status']=='needs_mpc_check'


def test_unidentified_tracks_use_a_tracklet_label_and_skip_the_mpc_lookup(tmp_path,monkeypatch):
    m,owner,other,first=known_pair(tmp_path,monkeypatch,'unmatched',None,None)
    key=next(i['key'] for i in reports.listing(m,owner)['items'])
    assert key.startswith('track-') and status(m,owner,key)['mpc']['state']=='not_applicable' and status(m,owner,key)['status']=='needs_names'
    reports.save_measurer(m,owner,'J. Doe',True,'FIRST');reports.approve(m,owner,key,True)
    batch=reports.create_batch(m,owner)
    value,entries=reports.batch_entries(m,owner,batch['id'])
    root=ET.fromstring(ades.document(value,entries))
    assert root.find('obsBlock/obsData/optical/trkSub').text.startswith('EW') and root.find('obsBlock/obsData/optical/permID') is None
    with pytest.raises(ArchiveError):ades.document({**value,'observers':[]},entries)


def test_loading_fields_and_saving_measurements_wait_for_a_saved_name(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.asteroids.api import router
    m,owner,job,path,packet,work=ready(tmp_path)
    app=FastAPI();app.include_router(router(m,lambda:None));client=TestClient(app);base=f'/asteroids/{owner}'
    assert client.get(base+'/measurer').json()=={'measurer':None}
    flag={'decision':'keep','marks':MARKS,'observer_code':'FIRST','reviewer_id':owner}
    refused=[client.post(f'{base}/jobs/{job}',json={'action':'load'}),client.post(f'{base}/jobs',json={'rubin':True,'execution':'server'}),
             client.post(f'{base}/jobs/{job}/device/{packet}/flags',json=flag)]
    assert all(r.status_code==422 and r.json()['detail'].startswith('Set your name') for r in refused),[r.text for r in refused]
    assert client.post(base+'/measurer',json={'name':'T. Est','consent':True,'observer_code':'FIRST'}).json()['name']=='T. Est'
    assert client.get(base+'/measurer').json()['measurer']['name']=='T. Est'
    saved=client.post(f'{base}/jobs/{job}/device/{packet}/flags',json=flag)
    assert saved.status_code==200 and saved.json()['decision']=='keep'
