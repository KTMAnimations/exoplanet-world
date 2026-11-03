from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pytest
from app.asteroids import rubin_search as rubin
from app.asteroids.archive import ArchiveError
from app.rubin.storage import read_json, atomic_json
from test_asteroid_shared import account
from test_asteroid_device import setup

NIGHT=60800.3


def visits(n=6):
    return [{'visit':1000+i,'band':'r','ra':270.5,'dec':-23.5,'mjd_utc':NIGHT+i*15/1440,'exptime':30.} for i in range(n)]


def field(n=6):
    return {'key':'abc123def456-00','group':'abc123def456','schema':'dp2','ra':270.5,'dec':-23.5,'night':60800,'ecliptic_latitude':-.1,'visits':visits(n),'span_minutes':75,'date':'2025-05-05'}


def rows(moving=True):
    out=[];sid=1
    for i,v in enumerate(visits()):
        tai=v['mjd_utc']+37/86400
        if moving: out.append({'visit':v['visit'],'detector':10,'diaSourceId':sid,'ssObjectId':0,'diaObjectId':5,'reliability':.9,'trailLength':0.,'ra':270.5+i*.0004,'dec':-23.5+i*.0001,'midpointMjdTai':tai,'snr':25.,'psfFlux':1200.,'psfFluxErr':40.,'band':'r'});sid+=1
        out.append({'visit':v['visit'],'detector':10,'diaSourceId':sid,'ssObjectId':777,'diaObjectId':6,'reliability':.95,'trailLength':0.,'ra':270.52+i*.0004,'dec':-23.52,'midpointMjdTai':tai,'snr':50.,'psfFlux':5000.,'psfFluxErr':40.,'band':'r'});sid+=1
        out.append({'visit':v['visit'],'detector':10,'diaSourceId':sid,'ssObjectId':0,'diaObjectId':7,'reliability':.2,'trailLength':0.,'ra':270.48,'dec':-23.48,'midpointMjdTai':tai,'snr':9.,'psfFlux':300.,'psfFluxErr':40.,'band':'r'});sid+=1
        out.append({'visit':v['visit'],'detector':10,'diaSourceId':sid,'ssObjectId':0,'diaObjectId':8,'reliability':.9,'trailLength':0.,'ra':270.49,'dec':-23.49,'midpointMjdTai':tai,'snr':30.,'psfFlux':900.,'psfFluxErr':40.,'band':'r'});sid+=1
    return out


def test_groups_tiles_and_cursor(tmp_path,monkeypatch):
    many=[{'visit':i,'band':'r','ra':270.5+(i%2)*.01,'dec':-23.5,'mjd_utc':NIGHT+i*.005,'exptime':30.} for i in range(5)]
    far=[{'visit':50+i,'band':'r','ra':10.,'dec':-70.,'mjd_utc':NIGHT+i*.005,'exptime':30.} for i in range(5)]
    found=rubin.groups(many+far,'dp2')
    assert len(found)==1 and len(found[0]['visits'])==5 and abs(found[0]['ecliptic_latitude'])<1
    assert 20<=len(rubin.tiles(found[0]))<=40 and rubin.tiles(found[0])[0]['ra']==pytest.approx(found[0]['ra'])
    monkeypatch.setattr(rubin,'query',lambda adql,maxrec=0:[{'visit':v['visit'],'band':'r','ra':v['ra'],'dec':v['dec'],'expMidptMJD':v['mjd_utc']+37/86400,'expTime':30.} for v in many] if 'dp2.Visit' in adql else [])
    items=rubin.fields(tmp_path)
    assert items and items[0]['schema']=='dp2' and items[0]['visits'][0]['mjd_utc']==pytest.approx(many[0]['mjd_utc'])
    monkeypatch.setattr(rubin,'query',lambda *a,**k:(_ for _ in ()).throw(AssertionError('cached')))
    assert rubin.fields(tmp_path)==items
    m,owner,job,path=setup(tmp_path)
    monkeypatch.setattr(rubin,'fields',lambda directory:items)  # The manager keeps its own cache directory.
    first=rubin.next_field(m,owner);second=rubin.next_field(m,owner)
    assert first['key']!=second['key'] and read_json(m.directory(owner)/'rubin-cursor.json')['position']==2


def test_run_links_unlinked_detections_and_skips_rubins_own_objects(tmp_path,monkeypatch):
    monkeypatch.setattr(rubin,'query',lambda adql,maxrec=0:rows() if 'DiaSource' in adql else [])
    monkeypatch.setattr(rubin,'cone',lambda ra,dec,mjd,directory:([],{'sha256':'x'}))
    result=rubin.run(field(),tmp_path)
    assert result['rubin']=={'detections':24,'linked_by_rubin':6,'candidates':12,'visits':6}
    assert len(result['tracks'])==1
    track=result['tracks'][0]
    assert track['catalog_status']=='unmatched' and len(track['observations'])==6 and track['observations'][0]['band']=='r'
    assert track['observations'][0]['mjd_utc']==pytest.approx(NIGHT) and track['observations'][0]['date_utc'].endswith('Z')
    assert result['observatory']['mpc_code']=='X05' and result['search']['width_arcmin']==36
    monkeypatch.setattr(rubin,'query',lambda adql,maxrec=0:rows(moving=False) if 'DiaSource' in adql else [])
    assert rubin.run(field(),tmp_path)['tracks']==[]


def test_access_requires_rights_and_a_token(tmp_path,monkeypatch):
    monkeypatch.delenv('RSP_TOKEN',raising=False);monkeypatch.delenv('EXOPLANET_WORLD_RUBIN_ACCOUNTS',raising=False)
    assert rubin.access('a')=={'allowed':False,'configured':False}
    monkeypatch.setenv('RSP_TOKEN','t');monkeypatch.setenv('EXOPLANET_WORLD_RUBIN_ACCOUNTS','a, b')
    assert rubin.access('a')['allowed'] and not rubin.access('c')['allowed']
    with pytest.raises(ArchiveError):rubin.require('c')


def test_manager_runs_rubin_tiles_on_the_server_and_reports_missing_image_access(tmp_path,monkeypatch):
    m,owner,job,path=setup(tmp_path)
    monkeypatch.setenv('RSP_TOKEN','t');monkeypatch.setenv('EXOPLANET_WORLD_RUBIN_ACCOUNTS',owner)
    monkeypatch.setattr(rubin,'fields',lambda directory:[field()])
    record=m.create(owner,rubin=True)
    assert record['dataset']=='rubin-abc123def456-00' and record['mode']=='images' and record['execution']=='server' and record['state']=='queued'
    other,_,_=account(m)
    with pytest.raises(ArchiveError):m.create(other,rubin=True)
    monkeypatch.setattr(rubin,'query',lambda adql,maxrec=0:rows() if 'DiaSource' in adql else [])
    monkeypatch.setattr(rubin,'cone',lambda ra,dec,mjd,directory:([],{'sha256':'x'}))
    m._run(m.directory(owner,record['id']))
    saved=m.get(owner,record['id'])
    assert saved['state']=='ready' and saved['message'].startswith('1 unlinked track to confirm') and len(saved['result']['tracks'])==1
    track=saved['result']['tracks'][0]
    assert m.images(owner,record['id'],track['id'])['state']=='queued'
    monkeypatch.setattr(rubin,'_cutout',lambda *a:(_ for _ in ()).throw(ArchiveError('The Rubin token lacks image access (read:image)')))
    m._images(m.directory(owner,record['id'])/track['id']/'images.json')
    state=read_json(m.directory(owner,record['id'])/track['id']/'images.json')
    assert state['state']=='unavailable' and 'read:image' in state['message']


def test_rubin_images_keep_display_pixels_and_an_older_render_is_redone_once(tmp_path,monkeypatch):
    import gzip,io
    import numpy as np
    from astropy.io import fits
    from astropy.wcs import WCS
    m,owner,job,path=setup(tmp_path)
    monkeypatch.setenv('RSP_TOKEN','t');monkeypatch.setenv('EXOPLANET_WORLD_RUBIN_ACCOUNTS',owner)
    monkeypatch.setattr(rubin,'fields',lambda directory:[field()])
    record=m.create(owner,rubin=True)
    monkeypatch.setattr(rubin,'query',lambda adql,maxrec=0:rows() if 'DiaSource' in adql else [])
    monkeypatch.setattr(rubin,'cone',lambda ra,dec,mjd,directory:([],{'sha256':'x'}))
    m._run(m.directory(owner,record['id']))
    track=m.get(owner,record['id'])['result']['tracks'][0]
    assert track['station']=='X05'
    def cutout(exposure,detector,ra,dec,size):
        w=WCS(naxis=2);w.wcs.crpix=[200,200];w.wcs.crval=[ra,dec];w.wcs.cdelt=[-.2/3600,.2/3600];w.wcs.ctype=['RA---TAN','DEC--TAN']
        data=np.random.default_rng(int(exposure)).normal(100.,5.,(400,400));data[195:205,195:205]=3000.
        stream=io.BytesIO();fits.PrimaryHDU(data,w.to_header()).writeto(stream);return stream.getvalue()
    monkeypatch.setattr(rubin,'_cutout',cutout)
    assert m.images(owner,record['id'],track['id'])['state']=='queued'
    directory=m.directory(owner,record['id'])/track['id']
    m._images(directory/'images.json')
    state=read_json(directory/'images.json')
    assert state['state']=='ready' and state['pixels'] and len(state['frames'])==len(track['observations'])
    frame=state['frames'][0]
    assert frame['minimum']<frame['auto_limits'][0]<frame['auto_limits'][1]<=frame['maximum']
    assert state['display']==2 and all(abs(f['sky']-100.)<1 for f in state['frames'])  # Each visit's sky is removed before the stretch.
    values=np.frombuffer(gzip.decompress((directory/'frame-0.u16.gz').read_bytes()),dtype='<u2')
    assert values.shape==(320*320,) and values.max()==65535 and (values==0).sum()==0
    assert m.images(owner,record['id'],track['id'])['state']=='ready'  # A render with pixels is not repeated.
    atomic_json(directory/'images.json',{k:v for k,v in state.items() if k!='pixels'})
    assert m.images(owner,record['id'],track['id'])['state']=='queued'  # An older render is redone...
    monkeypatch.setattr(rubin,'_cutout',lambda *a:(_ for _ in ()).throw(ArchiveError('cutouts down')))
    m._images(directory/'images.json')
    assert read_json(directory/'images.json')['state']=='ready'  # ...and kept when the new one fails.
