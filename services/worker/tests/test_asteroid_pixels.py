"""Pixel-level recovery, false-positive controls and known-object failure gates."""
from pathlib import Path
import sys
import json

import numpy as np
import pytest
from astropy.wcs import WCS
from astropy.wcs.utils import pixel_to_skycoord

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.asteroids import fields, known, pixels
from app.asteroids.api import Create
from app.asteroids.archive import ArchiveError
from app.asteroids.linker import associate


def frames(*, peak=120, motion=True, cosmic=False, masked=False, shift=0, seed=171):
    rng=np.random.default_rng(seed)
    yy,xx=np.mgrid[:384,:384]
    stars=[(x,y) for x in range(35,360,48) for y in range(35,360,48)]
    result=[]; truth=[]
    for i in range(5):
        w=WCS(naxis=2);w.wcs.crpix=[192.5,192.5];w.wcs.cdelt=[-.263/3600,.263/3600]
        w.wcs.crval=[205+shift*i/3600,-13];w.wcs.ctype=['RA---TAN','DEC--TAN']
        data=rng.normal(1000,5,xx.shape)
        for x,y in stars:data+=180*np.exp(-((xx-x)**2+(yy-y)**2)/(2*1.6**2))
        x,y=140+i*8,202+i*3
        if motion:data+=peak*np.exp(-((xx-x)**2+(yy-y)**2)/(2*1.6**2))
        if cosmic:
            # Single-pixel events follow a plausible moving path deliberately.
            data[y,x]+=3000
        mask=np.zeros(xx.shape,dtype=bool)
        if masked:mask[y,x]=True
        result.append({'id':f'f{i}','data':data,'mask':mask,'wcs':w,'header':{'GAINA':4},
                       'fwhm':3.768,'exptime':40,'mjd_utc':57512+i*5/1440})
        c=pixel_to_skycoord(x,y,w).icrs
        truth.append((c.ra.deg,c.dec.deg))
    return result,truth


def process(frames):
    groups=[pixels.detect(f)[0] for f in frames]
    moving,registration=pixels.moving_sources(groups,(205,-13))
    blind=[{k:s[k] for k in ('id','exposure','ra','dec','mjd_utc')} for s in moving]
    return associate(blind,limits=pixels.LIMITS),{s['id']:s for s in moving},registration


def test_independent_pixels_recover_motion_and_native_centroids():
    fs,truth=frames()
    result,measurements,registration=process(fs)
    assert len(result['tracks'])==1
    track=result['tracks'][0]
    assert len(track['detection_ids'])==5 and track['prediction_error_arcsec']<.2
    errors=[]
    for identity,(ra,dec) in zip(track['detection_ids'],truth):
        m=measurements[identity]
        errors.append(np.hypot((m['ra']-ra)*np.cos(np.deg2rad(dec)),m['dec']-dec)*3600)
    assert max(errors)<.12
    assert registration['stationary_detections_removed']>200


@pytest.mark.parametrize('options',[{'motion':False},{'motion':False,'cosmic':True},{'masked':True},{'peak':7}])
def test_static_noise_cosmic_mask_and_below_threshold_controls(options):
    result,_,_=process(frames(**options)[0])
    assert result['tracks']==[]


def test_bad_registration_never_becomes_motion():
    with pytest.raises(ArchiveError,match='registration'):
        process(frames(shift=1.2)[0])


def test_known_object_checks_require_all_epochs_and_distinguish_failures():
    obs=[{'exposure':str(i),'ra':205+i*.001,'dec':-13} for i in range(4)]
    cats={o['exposure']:[{'id':'123','name':'test','ra':o['ra'],'dec':o['dec'],'uncertainty_arcsec':.1}] for o in obs}
    assert known.classify(obs,cats)['catalog_status']=='catalog_match'
    assert known.classify(obs,{k:[] for k in cats})['catalog_status']=='unmatched'
    assert known.classify(obs,{'0':[]})['catalog_status']=='unchecked'
    cats['3']=[]
    assert known.classify(obs,cats)['catalog_status']=='ambiguous'
    cats['3']=[{'id':'123','name':'test','ra':obs[3]['ra'],'dec':-13,'uncertainty_arcsec':50}]
    assert known.classify(obs,cats)['catalog_status']=='ambiguous'


@pytest.mark.parametrize('payload',[b'{"error":"unavailable"}',b'null',b'<html>Error</html>',b'[{"Name":"missing positions"}]'])
def test_catalog_error_is_not_an_empty_sky(payload):
    with pytest.raises(ArchiveError):known.parse(payload)
    assert known.parse(b'[]')==[]


def test_known_query_is_topocentric_uncertainty_unfiltered_and_checksums_cached(tmp_path,monkeypatch):
    calls=[]
    def download(url,**kwargs):calls.append((url,kwargs));return b'[]'
    monkeypatch.setattr(known,'download',download)
    assert known.cone(205,-13,57512,tmp_path)[0]==[]
    params=calls[0][1]['params']
    assert params['-observer']=='W84' and params['-filter']==0 and params['TIME']==2457512.5
    known.cone(205,-13,57512,tmp_path)
    assert len(calls)==1
    p=next(p for p in tmp_path.glob('*.json') if '.receipt.' not in p.name);p.write_text('[ ]')
    with pytest.raises(ArchiveError,match='checksum'):known.cone(205,-13,57512,tmp_path)


def test_request_validation_and_pixel_coordinates_are_bounded():
    assert Create(search={'date':'2016-05-04','ra':205.18,'dec':-12.92}).search
    for data in ({},{'dataset':'a','search':{'date':'2016-05-04','ra':1,'dec':1}},
                 {'search':{'date':'2016-05-04','ra':float('nan'),'dec':1}}):
        with pytest.raises(ValueError):Create(**data)
    for data in ({'date':"2016-05-04' OR 1=1",'ra':1,'dec':1},
                 {'date':'2099-01-01','ra':1,'dec':1},{'date':'2016-05-04','ra':1,'dec':89}):
        with pytest.raises(ArchiveError):fields.validate(data)


def test_quality_masks_keep_transients_without_accepting_bad_pixels():
    mask,count=fields.quality_mask(np.arange(8,dtype=float),'V3.9.1')
    assert mask.tolist()==[False,True,True,True,True,True,True,False] and count==1
    mask,count=fields.quality_mask(np.array([0,1,2,4,16,64,128,129],dtype=float),'V3.4.0')
    assert mask.tolist()==[False,True,True,True,True,True,False,True] and count==2
    mask,count=fields.quality_mask(np.array([0,7,8]),'V4.10')
    assert mask.tolist()==[False,False,True] and count==1
    for values,version in (([9],'V4.10'),([256],'V3.4.0'),([0],'unknown'),([.5],'V3.9.1')):
        with pytest.raises(ArchiveError):fields.quality_mask(np.array(values),version)


def test_mask_extent_rounding_is_cropped_only_on_identical_native_grids():
    frame=frames(motion=False)[0][0];w=frame['wcs']
    flags=np.zeros((384,385));flags[40,50]=5
    aligned=fields.align_quality_mask(flags,(384,384),w,w)
    assert aligned.shape==(384,384) and aligned[40,50]==5
    shifted=w.deepcopy();shifted.wcs.crpix[0]+=.3
    with pytest.raises(ArchiveError,match='native pixel grid'):
        fields.align_quality_mask(flags,(384,384),w,shifted)
    with pytest.raises(ArchiveError,match='cover'):
        fields.align_quality_mask(flags[:,:380],(384,384),w,w)


def test_partial_exposure_failures_remain_in_exported_manifest(tmp_path,monkeypatch):
    monkeypatch.setattr(pixels,'metadata',lambda *args:([{'obs_id':str(i)} for i in range(5)],{}))
    def fail(*args):raise ArchiveError('bad quality mask')
    monkeypatch.setattr(pixels,'load_frame',fail)
    with pytest.raises(ArchiveError,match='Fewer than four'):
        pixels.run({'date':'2016-05-04','ra':205,'dec':-13},tmp_path)
    manifest=json.loads((tmp_path/'field-manifest.json').read_text())
    assert len(manifest['failed_exposures'])==5 and manifest['frames']==[]


def test_slow_movers_survive_the_stationary_filter_while_stars_do_not():
    at=lambda i:57512+i*2.5/1440
    stars=[[{'id':f'star-{i}-{k}','exposure':str(i),'mjd_utc':at(i),'ra':205+k*.01,'dec':-13+(k%7)*.004} for k in range(60)] for i in range(8)]
    slow=[{'id':f'slow-{i}','exposure':str(i),'mjd_utc':at(i),'ra':205.0005+i*0.7/3600,'dec':-13.02} for i in range(8)]  # 0.7″ per frame, below the 0.8″ radius
    moving,registration=pixels.moving_sources([stars[i]+[slow[i]] for i in range(8)],(205,-13))
    assert registration['stationary_detections_removed']==60*8
    assert sorted(m['id'] for m in moving)==[s['id'] for s in slow]
    flicker=[g+([{'id':f'flicker-{i}','exposure':str(i),'mjd_utc':at(i),'ra':205.0005,'dec':-13.03}] if i in (0,4,7) else []) for i,g in enumerate(stars)]
    moving,registration=pixels.moving_sources(flicker,(205,-13))
    assert not moving  # a star seen in only three frames spread across the night is still a star



def test_measurements_on_fixed_sources_are_flagged_and_real_motion_is_not():
    # A close pair detected one component at a time can pass the stationary
    # filter and link into a plausible track; its points sit on fixed sources.
    fs,truth=frames()
    yy,xx=np.mgrid[:384,:384]
    for f in fs:
        f['data']=f['data']+400*np.exp(-((xx-260)**2+(yy-90)**2)/(2*1.6**2))+400*np.exp(-((xx-272)**2+(yy-93)**2)/(2*1.6**2))
    def point(i,x,y):
        c=pixel_to_skycoord(x,y,fs[i]['wcs']).icrs
        return {'id':f'p{i}','exposure':fs[i]['id'],'mjd_utc':fs[i]['mjd_utc'],'ra':c.ra.deg,'dec':c.dec.deg}
    pair=[point(i,*((260,90) if i<2 else (272,93))) for i in range(5)]
    assert pixels.static_points(pair,fs)=={p['id'] for p in pair}
    mover=[{'id':f'm{i}','exposure':f['id'],'mjd_utc':f['mjd_utc'],'ra':ra,'dec':dec} for i,(f,(ra,dec)) in enumerate(zip(fs,truth))]
    assert pixels.static_points(mover,fs)==set()
    groups=[pixels.detect(f)[0] for f in fs]
    moving,_=pixels.moving_sources(groups,(205,-13))
    result,tracks=pixels.link(moving,fs)
    assert len(tracks)==1 and len(tracks[0]['detection_ids'])==5 and result['static_tracks_withheld']==0


def test_full_field_run_links_renders_and_reports_fixed_source_accounting(tmp_path,monkeypatch):
    fs,_=frames()
    for f in fs:f['provenance']={'image':{'url':f['id'],'sha256':'0'*64}}
    by_id={f['id']:f for f in fs}
    monkeypatch.setattr(pixels,'metadata',lambda search,directory:([{'obs_id':f['id']} for f in fs],{}))
    monkeypatch.setattr(pixels,'load_frame',lambda row,search,directory:by_id[row['obs_id']])
    monkeypatch.setattr(pixels,'cone',lambda ra,dec,mjd,directory:([],{'sha256':'empty'}))
    result=pixels.run({'date':'2016-05-04','ra':205,'dec':-13},tmp_path)
    track,=result['tracks']
    assert track['catalog_status']=='unmatched' and len(track['observations'])==5
    assert result['method']=='decam-pixels-v4' and result['static_detections_removed']==0 and result['static_tracks_withheld']==0
    assert json.loads((tmp_path/track['id']/'images.json').read_text())['state']=='ready'


def test_split_peaks_of_one_source_become_one_measurement():
    a={'id':'a','x':100.,'y':100.,'snr':20.};b={'id':'b','x':101.,'y':100.4,'snr':25.};c={'id':'c','x':110.,'y':100.,'snr':9.}
    assert [m['id'] for m in pixels.unique([a,b,c],fwhm=4.5)]==['b','c']
    assert pixels.unique([],fwhm=4.5)==[]
