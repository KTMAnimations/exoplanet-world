"""Device I/O never executes the server detector; accepted output stays attributable."""
import base64,copy,io,json
from pathlib import Path
import sys
from uuid import uuid4
from unittest.mock import Mock
import pytest
from PIL import Image
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.asteroids import device,pixels,fields
from app.asteroids.manager import AsteroidManager,Cancelled
from app.asteroids.archive import ArchiveError
from app.rubin.storage import atomic_json,read_json,digest
from astropy.time import Time


def setup(tmp_path):
 m=AsteroidManager(root=tmp_path);m.thread=Mock();m.thread.is_alive.return_value=True
 owner=str(uuid4());j=m.create(owner,survey=True,execution='browser');path=m.directory(owner,j['id'])
 return m,owner,j['id'],path


def test_user_request_prepares_bytes_without_any_server_pixel_analysis(tmp_path,monkeypatch):
 m,owner,job,path=setup(tmp_path)
 assert m.get(owner,job)['state']=='ready' and not m.get(owner,job)['device_work']
 from app.asteroids import survey
 search={'date':'2024-03-04','ra':150.,'dec':3.}
 monkeypatch.setattr(survey,'plan',lambda *a,**k:{'fields':[search],'sources':[],'sha256':'test'})
 rows=[{'obs_id':str(i),'access_url':f'image{i}','mask_url':f'mask{i}'} for i in range(4)]
 monkeypatch.setattr(fields,'metadata',lambda *a:(rows,{}))
 def fetch(url,search,directory):
  directory.mkdir(parents=True,exist_ok=True);p=directory/(url+'.fits.gz');p.write_bytes(b'archive fixture')
  return p,{'sha256':'original','url':url}
 monkeypatch.setattr(fields,'fetch',fetch)
 monkeypatch.setattr(pixels,'run',lambda *a,**k:pytest.fail('Server ran the detector'))
 m.action(owner,job,'load',stream=True);m._run(path);record=m.get(owner,job)
 assert record['state']=='ready' and len(record['device_work']['files'])==8
 assert not list(path.rglob('*.fits.gz'))
 identity=record['device_work']['id']
 item=device.source(m,path,identity,0);assert item['kind']=='image'
 assert device.asset(path,identity,0).read_bytes()==b'archive fixture'
 assert len(list(path.rglob('*.fits.gz')))==1
 assert device.source(m,path,identity,0)==item
 with pytest.raises(ArchiveError,match='Reload'):m.action(owner,job,'load')
 m.action(owner,job,'load',stream=True);assert m.get(owner,job)['device_work']['id']==identity
 assert m.get(owner,job)['state']=='ready'
 with pytest.raises(Cancelled):m.checkpoint(path,server_analysis=True)
 with pytest.raises(ArchiveError):device.asset(path,identity,99)


def test_viewing_then_next_is_not_a_completed_negative_analysis(tmp_path):
 m,owner,job,path,identity,submission=prepared(tmp_path)
 m.action(owner,job,'next')
 r=m.get(owner,job)
 assert r['survey']['skipped']==1 and r['survey']['searched']==0 and r['survey']['failed']==0
 assert r['survey']['cursor']==1 and r['result'] is None and not r['device_work']
 assert m.export(owner,job)['viewed_fields'][0]['reason']=='Viewed without scientific analysis'
 with pytest.raises(ArchiveError):device.commit(m,path,identity,submission)


def test_lazy_result_requires_quality_masks_even_if_client_says_analysis_is_complete(tmp_path):
 m,owner,job,path,identity,submission=prepared(tmp_path)
 work=read_json(path/'device'/identity/'packet.json');work.update(lazy_sources=True,files=[{'kind':'image'},{'kind':'mask'}])
 atomic_json(path/'device'/identity/'packet.json',work)
 atomic_json(path/'device'/identity/'file-0.json',{'kind':'image'})
 with pytest.raises(ArchiveError,match='quality masks'):device.commit(m,path,identity,submission)
 assert m.get(owner,job)['result'] is None


def prepared(tmp_path):
 m,owner,job,path=setup(tmp_path);identity='a'*20;search={'date':'2024-03-04','ra':150.,'dec':3.}
 rows=[{'obs_id':f'exp{i}','date_obs':f'2024-03-04T00:{i*10:02d}:00','exptime':60.} for i in range(4)]
 work={'id':identity,'sha256':'b'*64,'target':{'kind':'survey','index':0},'search':search,'rows':rows,'files':[],'implementation_sha256':device.source_hashes()}
 atomic_json(path/'device'/identity/'packet.json',work);atomic_json(path/'device-work.json',work)
 atomic_json(path/'search-plan.json',{'fields':[search]})
 m._update(path,device_target=work['target'])
 obs=[{'id':str(i),'exposure':r['obs_id'],'mjd_utc':float(Time(r['date_obs'],scale='utc').mjd)+30/86400,'ra':150.+i*.001,'dec':3.,'uncertainty_arcsec':.3,'date_utc':r['date_obs'],'exptime':60.} for i,r in enumerate(rows)]
 track={'id':'c'*20,'catalog_status':'unmatched','observations':obs}
 for i,r in enumerate(rows):atomic_json(path/'device'/identity/f'known-{i}.json',{'exposure':r['obs_id'],'objects':[],'receipt':{'sha256':'catalog'}})
 image=io.BytesIO();Image.new('L',(320,320)).save(image,format='PNG')
 display={'manifest':{'frames':[{'index':i,'width':320} for i in range(4)]},'frames':[base64.b64encode(image.getvalue()).decode()]*4}
 submission={'packet_sha256':work['sha256'],'result':{'tracks':[track],'implementation_sha256':device.source_hashes(),'detections':4,'source':{},'coordinate_frame':'ICRS','time_scale':'UTC','observatory':{'mpc_code':'W84'}},'images':{track['id']:display}}
 return m,owner,job,path,identity,submission


def test_commit_is_idempotent_and_catalog_status_is_not_trusted(tmp_path):
 m,owner,job,path,identity,submission=prepared(tmp_path)
 device.commit(m,path,identity,submission);device.commit(m,path,identity,submission)
 r=m.get(owner,job);assert r['survey']['cursor']==1 and len(r['result']['tracks'])==1
 assert r['result']['tracks'][0]['images']['state']=='ready'
 assert not r['device_work']
 # Recover a crash after publishing the field but before the final receipt.
 (path/'device'/identity/'committed.json').unlink()
 record=read_json(path/'job.json');record['survey']['cursor']=0;atomic_json(path/'job.json',record)
 device.commit(m,path,identity,submission)
 assert m.get(owner,job)['survey']['cursor']==1
 m.review(owner,job,'c'*20,'keep',observer_code='TEST',reviewer_id=owner)
 assert read_json(path/('c'*20)/'followup.json')['state']=='pending'
 changed=copy.deepcopy(submission);changed['result']['detections']=100
 with pytest.raises(ArchiveError):device.commit(m,path,identity,changed)


def test_tampered_inputs_and_missing_images_cannot_publish(tmp_path):
 m,owner,job,path,identity,submission=prepared(tmp_path)
 for mutate in [lambda s:s.update(packet_sha256='d'*64),lambda s:s['result']['implementation_sha256'].clear(),
                lambda s:s['result']['tracks'][0]['observations'][0].update(ra=10),lambda s:s.update(images={})]:
  bad=copy.deepcopy(submission);mutate(bad)
  with pytest.raises(ArchiveError):device.commit(m,path,identity,bad)
 assert m.get(owner,job)['result'] is None
 # No cached catalog checks means unchecked, even if the device says unmatched.
 for p in (path/'device'/identity).glob('known-*.json'):p.unlink()
 device.commit(m,path,identity,submission)
 r=m.get(owner,job);assert r['result']['tracks']==[] and r['survey']['unchecked']==1


def test_skipped_field_is_not_counted_as_a_negative_search(tmp_path):
 m,owner,job,path,identity,submission=prepared(tmp_path)
 device.skip(m,path,'No usable image coverage')
 r=m.get(owner,job);assert r['survey']['failed']==1 and r['survey']['searched']==0 and r['survey']['cursor']==1
 assert not r['device_work']
 with pytest.raises(ArchiveError):device.commit(m,path,identity,submission)
 with pytest.raises(ArchiveError):device.skip(m,path,'Again')
