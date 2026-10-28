"""Regression coverage for real detector lookup and review queue limits."""
import io
from pathlib import Path
from uuid import uuid4
import sys
import numpy as np
import pytest
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.asteroids import images
from app.asteroids.archive import ArchiveError
from app.asteroids.manager import AsteroidManager
from app.rubin.storage import atomic_json


def test_incomplete_known_checks_retry_without_removing_evidence(tmp_path):
    manager=AsteroidManager(root=tmp_path)
    owner,job=str(uuid4()),str(uuid4());path=manager.directory(owner,job)
    atomic_json(path/'job.json',{'id':job,'dataset':'pixels-test','mode':'images','state':'ready'})
    atomic_json(path/'result.json',{'tracks':[],'known_object_failures':[{'exposure':'e','reason':'Service unavailable'}]})
    atomic_json(path/'reviews.json',{'saved':'retained'})
    record=manager.action(owner,job,'retry')
    assert record['state']=='queued' and record['result']['known_object_failures']
    assert (path/'reviews.json').exists()


def observation():
    return {'ra':205.89,'dec':-13.195,'mjd_utc':float(Time('2016-05-04T01:17:35.735',scale='utc').mjd),'exptime':40}


def test_lookup_uses_exposure_identity_and_detector_footprint_not_sia_centers(tmp_path,monkeypatch):
    calls=[]
    def query(sql,directory):
        calls.append(sql)
        return [{'access_url':'https://datalab.noirlab.edu/svc/cutout?col=&siaRef=example.fits.fz&extn=46','date_obs':'2016-05-04T01:17:15.735','exptime':40,'proctype':'InstCal','prodtype':'image'},
                {'access_url':'https://example.invalid/evil'}],{}
    monkeypatch.setattr(images,'query',query)
    rows=images.exposure_metadata(205.89,-13.195,tmp_path,[observation()])
    assert len(rows)==1
    assert 'ct4m20160504t011715' in calls[0]
    assert 'spat_lolimit1' in calls[0] and "proctype='InstCal'" in calls[0]
    assert '&POS=205.890000000,-13.195000000' in rows[0]['access_url']
    assert '%2C' not in rows[0]['access_url']


def test_new_lookup_rejects_truncated_metadata(tmp_path,monkeypatch):
    monkeypatch.setattr(images,'query',lambda *args:([{}]*257,{}))
    with pytest.raises(ArchiveError,match='Too many'):images.exposure_metadata(1,2,tmp_path,[observation()])


def test_recovered_detector_still_requires_the_correct_fits_time(tmp_path,monkeypatch):
    row={'access_url':'https://datalab.noirlab.edu/svc/cutout?siaRef=example.fits.fz&extn=46','date_obs':'2016-05-04T01:17:15.735','exptime':40,'proctype':'InstCal','prodtype':'image'}
    monkeypatch.setattr(images,'exposure_metadata',lambda *args:[row])
    w=WCS(naxis=2);w.wcs.crpix=[100,100];w.wcs.crval=[205.89,-13.195];w.wcs.cdelt=[-.0001,.0001];w.wcs.ctype=['RA---TAN','DEC--TAN']
    h=w.to_header();h['DATE-OBS']='2016-05-05T01:17:15.735';h['EXPTIME']=40;h['TIMESYS']='UTC'
    stream=io.BytesIO();fits.PrimaryHDU(np.ones((200,200)),h).writeto(stream)
    monkeypatch.setattr(images,'download',lambda *a,**k:stream.getvalue())
    with pytest.raises(ArchiveError,match='No image passed'):images.prepare_images([observation()],tmp_path)
    assert not (tmp_path/'frame-0.png').exists()


def test_failed_legacy_lookup_retries_but_a_current_failure_is_not_an_endless_loop(tmp_path):
    atomic_json(tmp_path/'images.json',{'state':'unavailable','message':'legacy lookup failed'})
    assert AsteroidManager._image_state(tmp_path)=={'state':'not_loaded'}
    atomic_json(tmp_path/'images.json',{'state':'unavailable','version':images.IMAGE_VERSION})
    assert AsteroidManager._image_state(tmp_path)['state']=='unavailable'
    atomic_json(tmp_path/'images.json',{'state':'ready','frames':[]})
    assert AsteroidManager._image_state(tmp_path)['state']=='ready'


def test_image_requests_continue_past_twenty_objects_without_deleting_evidence(tmp_path):
    manager=AsteroidManager(root=tmp_path);owner,job=str(uuid4()),str(uuid4());path=manager.directory(owner,job)
    atomic_json(path/'job.json',{'id':job,'dataset':'test','state':'ready','created_at':'2026-01-01'})
    tracks=[{'id':f'{i:020x}','observations':[]} for i in range(25)]
    atomic_json(path/'result.json',{'tracks':tracks})
    for t in tracks:assert manager.images(owner,job,t['id'])['state']=='queued'
    assert len(list(path.glob('*/images.json')))==25
