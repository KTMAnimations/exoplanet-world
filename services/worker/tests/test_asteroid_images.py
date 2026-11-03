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


def test_display_steps_round_trip_with_no_data_as_zero(tmp_path):
    import gzip
    from app.asteroids import steps
    first = np.full((4,4), 10.); first[0,0] = np.nan; first[3,3] = 110.
    second = np.full((4,4), 50.)
    metadata = steps.quantize([first, second], tmp_path)
    assert [m['minimum'] for m in metadata] == [10., 50.] and metadata[0]['maximum'] == 110. and metadata[1]['maximum'] == 51.
    assert metadata[0]['auto_limits'] == metadata[1]['auto_limits'] and 10. <= metadata[0]['auto_limits'][0] < metadata[0]['auto_limits'][1] <= 110.
    decoded = np.frombuffer(gzip.decompress((tmp_path/'frame-0.u16.gz').read_bytes()), dtype='<u2').reshape(4,4)
    # Top row first: the NaN at the array's row 0 lands on the bottom row of the display.
    assert decoded[3,0] == 0 and decoded[0,3] == 65535 and decoded[1,1] == 1 and (decoded > 0).sum() == 15
    assert np.frombuffer(gzip.decompress((tmp_path/'frame-1.u16.gz').read_bytes()), dtype='<u2').min() == 1


def test_sky_level_ignores_stars_and_missing_pixels():
    from app.asteroids import steps
    frame = np.random.default_rng(1).normal(500., 5., (100, 100)); frame[40:50, 40:50] = 20000.; frame[:10] = np.nan
    assert abs(steps.sky_level(frame) - 500.) < 1 and steps.sky_level(np.full((3, 3), np.nan)) == 0.


def test_frames_with_different_skies_are_shown_at_the_same_background(tmp_path,monkeypatch):
    """Twilight or moonlight in early exposures must not wash them out under the shared stretch."""
    import gzip
    from PIL import Image
    from app.asteroids import steps
    start = Time('2016-05-04T01:17:15.735', scale='utc')
    rows, files, observations = [], {}, []
    for i, sky in enumerate((1000., 200.)):
        stamp = Time(start.mjd + i * 600 / 86400, format='mjd', scale='utc')
        url = f'https://datalab.noirlab.edu/svc/cutout?siaRef=example-{i}.fits.fz&extn=46'
        rows.append({'access_url': url, 'date_obs': stamp.isot, 'exptime': 40, 'proctype': 'InstCal', 'prodtype': 'image'})
        w = WCS(naxis=2); w.wcs.crpix = [200, 200]; w.wcs.crval = [205.89, -13.195]; w.wcs.cdelt = [-.0001, .0001]; w.wcs.ctype = ['RA---TAN', 'DEC--TAN']
        h = w.to_header(); h['DATE-OBS'] = stamp.isot; h['EXPTIME'] = 40; h['TIMESYS'] = 'UTC'
        data = np.random.default_rng(i).normal(sky, 5., (400, 400)); data[150:156, 150:156] += 300.
        stream = io.BytesIO(); fits.PrimaryHDU(data, h).writeto(stream); files[url] = stream.getvalue()
        observations.append({'ra': 205.89, 'dec': -13.195 + i * 2e-4, 'mjd_utc': stamp.mjd + 20 / 86400, 'exptime': 40})
    monkeypatch.setattr(images, 'exposure_metadata', lambda *args: rows)
    monkeypatch.setattr(images, 'download', lambda url, **k: files[url])
    result = images.prepare_images(observations, tmp_path)
    assert result['display'] == steps.DISPLAY and [round(f['sky']) for f in result['frames']] == [1000, 200]
    assert result['frames'][0]['auto_limits'] == result['frames'][1]['auto_limits']
    backgrounds = []
    for i, frame in enumerate(result['frames']):
        q = np.frombuffer(gzip.decompress((tmp_path/f'frame-{i}.u16.gz').read_bytes()), dtype='<u2')
        values = frame['minimum'] + (q[q > 0].astype(float) - 1) * (frame['maximum'] - frame['minimum']) / 65534
        backgrounds.append(float(np.median(values)))
        assert values.max() > 250  # The star keeps its brightness above the sky.
    assert all(abs(b) < 2 for b in backgrounds)
    greys = [float(np.median(np.asarray(Image.open(tmp_path/f'frame-{i}.png'))[np.asarray(Image.open(tmp_path/f'frame-{i}.png')) > 0])) for i in range(2)]
    assert abs(greys[0] - greys[1]) <= 2


def test_renders_from_before_sky_removal_are_rendered_again_once(tmp_path):
    from app.asteroids import steps
    manager=AsteroidManager(root=tmp_path);owner,job=str(uuid4()),str(uuid4());path=manager.directory(owner,job)
    atomic_json(path/'job.json',{'id':job,'dataset':'test','state':'ready','created_at':'2026-01-01'})
    track='0'*20;atomic_json(path/'result.json',{'tracks':[{'id':track,'observations':[]}]})
    stale={'state':'ready','pixels':True,'frames':[]}
    atomic_json(path/track/'images.json',stale)
    assert AsteroidManager._image_state(path/track)['pixels'] is False  # The viewer asks for a new render...
    state=manager.images(owner,job,track)
    assert state['state']=='queued' and state['previous']==stale  # ...which keeps the old one if it fails.
    atomic_json(path/track/'images.json',{**stale,'display':steps.DISPLAY})
    assert AsteroidManager._image_state(path/track)['pixels'] is True and manager.images(owner,job,track)['state']=='ready'
