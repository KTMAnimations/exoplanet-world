from pathlib import Path
import copy,sys
import numpy as np
import pytest
from astropy.wcs import WCS
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.asteroids import findings, device
from app.asteroids.manual_pixels import centroid
from app.asteroids.archive import ArchiveError
from app.rubin.storage import atomic_json,read_json,file_hash,digest
from test_asteroid_device import prepared
from test_asteroid_shared import account


def marks():return [{'index':0,'x':.4,'y':.5},{'index':3,'x':.6,'y':.5}]


def test_human_flag_survives_expired_reservation_and_keeps_attribution_and_undo(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    flag=findings.save(m,path,identity,marks(),'keep','FIRST',owner)
    assert flag['state']=='pending' and flag['observer_code']=='FIRST'
    assert findings.listing(m,owner)==[flag] and findings.listing(m,account(m)[0])==[]
    m.action(owner,job,'next')
    assert findings.get(path,identity,flag['id'])['decision']=='keep'
    undone=findings.save(m,path,identity,marks(),'unreviewed','FIRST',owner)
    assert undone['history'][0]['decision']=='keep' and not findings.pending(path,identity)
    assert len(findings.listing(m,owner))==1
    assert m.get(owner,job)['survey']['searched']==0


def test_marks_cannot_be_forged_for_another_observer_or_invalid_frames(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    with pytest.raises(ArchiveError):findings.save(m,path,identity,marks(),'keep','FIRST',account(m)[0])
    with pytest.raises(ArchiveError):findings.save(m,path,identity,[marks()[0]]*2,'keep','FIRST',owner)
    with pytest.raises(ArchiveError):findings.save(m,path,identity,[marks()[0],{'index':40,'x':.5,'y':.5}],'keep','FIRST',owner)


def test_legacy_automatic_motion_is_not_reused_for_human_flags(tmp_path,monkeypatch):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    work=device.packet(path,identity);track=copy.deepcopy(submission['result']['tracks'][0]);track['catalog_status']='ambiguous'
    atomic_json(path/'fields'/'0000'/'result.json',{'tracks':[track]})
    flag=findings.save(m,path,identity,marks(),'keep','FIRST',owner)
    assert flag['state']=='pending' and 'result' not in flag
    assert not (path/'reviews.json').exists()
    assert m.get(owner,job)['survey']['searched']==0


def test_failed_measurement_retains_flag_and_does_not_complete_field(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    flag=findings.save(m,path,identity,marks(),'unsure','FIRST',owner)
    response=findings.complete(m,path,identity,flag['id'],{'packet_sha256':device.packet(path,identity)['sha256'],'method_sha256':flag['method_sha256'],'result':{'track':None,'reason':'Insufficient signal'}})
    assert response['state']=='needs_review' and response['decision']=='unsure'
    assert findings.pending(path,identity)
    assert m.get(owner,job)['survey']['searched']==0 and not (path/'reviews.json').exists()
    with pytest.raises(ArchiveError):findings.complete(m,path,identity,flag['id'],{'packet_sha256':'0'*64,'method_sha256':flag['method_sha256'],'result':{}})


def test_guided_centroid_recovers_subpixel_source_and_rejects_noise_or_mask():
    rng=np.random.default_rng(470);yy,xx=np.mgrid[:80,:80];wcs=WCS(naxis=2)
    wcs.wcs.crpix=[40.5,40.5];wcs.wcs.cdelt=[-.26/3600,.26/3600];wcs.wcs.crval=[150,2];wcs.wcs.ctype=['RA---TAN','DEC--TAN']
    from astropy.wcs.utils import pixel_to_skycoord
    seed=pixel_to_skycoord(40,40,wcs).icrs
    background=rng.normal(100,2,(80,80));source=background+120*np.exp(-((xx-40.2)**2+(yy-39.7)**2)/(2*1.3**2))
    frame={'data':source,'mask':np.zeros((80,80),dtype=bool),'wcs':wcs,'fwhm':3.1,'header':{'GAINA':1},'id':'frame','mjd_utc':59000.,'exptime':60}
    measured=centroid(frame,(seed.ra.deg,seed.dec.deg))
    assert measured and abs(measured['x']-40.2)<.15 and abs(measured['y']-39.7)<.15 and measured['snr']>=7
    frame['mask'][40,40]=True;assert centroid(frame,(seed.ra.deg,seed.dec.deg)) is None
    frame['mask'][:]=False;frame['data']=background;assert centroid(frame,(seed.ra.deg,seed.dec.deg)) is None



def test_guided_measurement_recentres_on_a_faint_source_beside_the_mark_and_names_the_failed_check():
    from app.asteroids.manual_pixels import measure
    rng=np.random.default_rng(471);yy,xx=np.mgrid[:80,:80];wcs=WCS(naxis=2)
    wcs.wcs.crpix=[40.5,40.5];wcs.wcs.cdelt=[-.26/3600,.26/3600];wcs.wcs.crval=[150,2];wcs.wcs.ctype=['RA---TAN','DEC--TAN']
    from astropy.wcs.utils import pixel_to_skycoord
    seed=pixel_to_skycoord(40,40,wcs).icrs
    background=rng.normal(100,2,(80,80))
    # About an arcsecond (2.8 px) from the mark and too faint for the blind 7-sigma floor.
    faint=background+11*np.exp(-((xx-42.2)**2+(yy-38.2)**2)/(2*1.3**2))
    frame={'data':faint,'mask':np.zeros((80,80),dtype=bool),'wcs':wcs,'fwhm':3.1,'header':{'GAINA':1},'id':'frame','mjd_utc':59000.,'exptime':60}
    found,reason=measure(frame,(seed.ra.deg,seed.dec.deg))
    assert found and reason is None and abs(found['x']-42.2)<.5 and abs(found['y']-38.2)<.5 and 5<=found['snr']<7
    rejected,reason=measure(frame,(seed.ra.deg,seed.dec.deg),min_snr=7)
    assert rejected is None and reason.endswith('below the 7 sigma floor')
    frame['mask'][38,42]=True
    assert measure(frame,(seed.ra.deg,seed.dec.deg))==(None,'Masked or invalid pixels inside the aperture')
    frame['mask'][:]=False;frame['data']=background
    nothing,reason=measure(frame,(seed.ra.deg,seed.dec.deg))
    assert nothing is None and (reason=='No signal above the background' or reason.endswith('below the 5 sigma floor'))

def test_retired_whole_field_result_api_cannot_restore_automatic_results(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.asteroids.api import router
    m,owner,job,path,identity,submission=prepared(tmp_path)
    app=FastAPI();app.include_router(router(m,lambda:None))
    response=TestClient(app).post(f'/asteroids/{owner}/jobs/{job}/device/{identity}/result',json=submission)
    assert response.status_code==410 and 'only from automatic search' in response.json()['detail']
    assert not (path/'result.json').exists()


def test_measured_circles_cover_every_exposure_and_round_trip_the_preview_grid(tmp_path):
    from app.asteroids.previews import measured_positions
    from app.asteroids.browser_pixels import sky_marks
    m,owner,job,path,identity,submission=prepared(tmp_path)
    work=device.packet(path,identity);observations=submission['result']['tracks'][0]['observations']
    circles=measured_positions(work,observations)
    assert [p['index'] for p in circles]==list(range(4))
    recovered=sky_marks(work,circles)
    for actual,expected in zip(recovered,observations):
        assert actual['ra']==pytest.approx(expected['ra'],abs=1e-9)
        assert actual['dec']==pytest.approx(expected['dec'],abs=1e-9)


def test_exclusions_archive_results_revoke_old_vote_and_reject_stale_or_excluded_measurements(tmp_path,monkeypatch):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    work=device.packet(path,identity)
    work['rows'].append({**work['rows'][-1],'obs_id':'exp4','date_obs':'2024-03-04T00:40:00'})
    atomic_json(path/'device'/identity/'packet.json',work)
    monkeypatch.setattr(findings.identification,'classify',lambda *args:{'catalog_status':'ambiguous','catalog_id':None})
    flag=findings.save(m,path,identity,marks(),'keep','FIRST',owner)
    payload={'packet_sha256':work['sha256'],'method_sha256':flag['method_sha256'],'analysis_revision':0,
             'result':{'track':submission['result']['tracks'][0],'images':submission['images']['c'*20]}}
    measured=findings.complete(m,path,identity,flag['id'],payload)
    assert len(measured['measured_marks'])==4
    old_track=measured['track_id']
    changed=findings.save(m,path,identity,marks(),'keep','FIRST',owner,[1],True)
    assert changed['id']==flag['id'] and changed['state']=='pending' and 'result' not in changed
    assert changed['analysis_revision']==1 and changed['excluded_frames']==[1]
    assert read_json(path/'reviews.json')[old_track]['decision']=='unreviewed'
    assert not m.get(owner,job)['result']['tracks']
    saved=read_json(path/'device'/identity/'findings'/flag['id']/'analyses'/'0.json')
    derived={'mag','mag_uncertainty','band'}
    assert saved['result']['track']['observations']==[{k:v for k,v in o.items() if k not in derived} for o in measured['result']['track']['observations']]
    with pytest.raises(ArchiveError,match='selection changed'):findings.complete(m,path,identity,flag['id'],payload)
    with pytest.raises(ArchiveError,match='Invalid measured position'):findings.complete(m,path,identity,flag['id'],{**payload,'analysis_revision':1})
    with pytest.raises(ArchiveError,match='four'):findings.save(m,path,identity,marks(),'keep','FIRST',owner,[1,2],True)
    revised=findings.save(m,path,identity,marks(),'unsure','FIRST',owner)
    assert revised['excluded_frames']==[1] and revised['analysis_revision']==1


def test_marking_the_same_object_again_revises_its_flag(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    first=findings.save(m,path,identity,marks(),'keep','FIRST',owner)
    again=findings.save(m,path,identity,[{'index':0,'x':.405,'y':.503},{'index':3,'x':.597,'y':.5}],'unsure','FIRST',owner)
    assert again['id']==first['id'] and again['marks']==first['marks'] and again['decision']=='unsure'
    other=findings.save(m,path,identity,[{'index':0,'x':.2,'y':.2},{'index':3,'x':.3,'y':.2}],'keep','FIRST',owner)
    assert other['id']!=first['id'] and len(findings.listing(m,owner))==2


def test_later_measurement_of_the_same_object_is_labelled_not_rewritten():
    obs=[{'exposure':f'e{i}','ra':150+i*1e-4,'dec':3.} for i in range(4)]
    first={'id':'a','packet_id':'p','decision':'keep','created_at':'1','updated_at':'1','result':{'track':{'observations':obs}}}
    twin={**first,'id':'b','created_at':'2','result':{'track':{'observations':[{**o,'ra':o['ra']+.3/3600} for o in obs]}}}
    other={**first,'id':'c','created_at':'3','result':{'track':{'observations':[{**o,'dec':3.01} for o in obs]}}}
    undone={**twin,'id':'d','decision':'unreviewed'}
    findings.mark_duplicates([other,twin,first,undone])
    assert twin['duplicate_of']=='a' and not any('duplicate_of' in f for f in (first,other,undone))


def test_saved_measurements_show_each_images_catalogs_and_magnitude(tmp_path):
    from astropy.io import fits
    from app.asteroids import calibration
    work={'id':'p','rows':[{'obs_id':'e0'},{'obs_id':'e1'}],'files':[{'row':0,'kind':'image','stored_path':'a.fits.gz','stored_sha256':'a'},
          {'row':1,'kind':'image','stored_path':'missing.fits.gz','stored_sha256':'b'}]}
    header=fits.Header({'ASTRMREF':'Gaia-2','PHOTREF':'PS1','MAGZERO':31.347,'BAND':'VR'})
    fits.PrimaryHDU(np.zeros((2,2)),header=header).writeto(tmp_path/'a.fits.gz')
    track={'observations':[{'exposure':'e0','flux':1000.,'snr':50.},{'exposure':'e1','flux':1000.,'snr':50.}]}
    shown=calibration.calibrate(tmp_path,work,track)
    first,missing=shown['observations']
    assert first['mag']==pytest.approx(31.347-7.5) and first['mag_uncertainty']==pytest.approx(.0217,abs=1e-4) and first['band']=='VR'
    assert missing['mag'] is None and missing['band'] is None and 'mag' not in track['observations'][0]
    assert shown['calibration']=={'astrometric_catalog':['Gaia DR2'],'photometric_catalog':['Pan-STARRS1'],'bands':['VR'],'programs':None,'observers':None,'images':1}
