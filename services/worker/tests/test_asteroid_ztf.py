from pathlib import Path
import io,json,sys
import xml.etree.ElementTree as ET
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import numpy as np
import pytest
from app.asteroids import ades, objects, reports, ztf, ztf_review
from app.asteroids.archive import ArchiveError
from app.rubin.storage import read_json
from test_asteroid_device import setup

HORIZONS_TEXT="""header\n$$SOE\n2020-Oct-01 00:00,*, ,   37.70000,    7.50000,   19.800,   n.a.,      4.301,      2.589,\n 2020-Oct-02 00:00,*, ,   37.75000,    7.52000,   19.900,   n.a.,      4.3,      2.5,\n 2020-Oct-03 00:00,*, ,   37.80000,    7.54000,   22.900,   n.a.,      4.3,      2.5,\n$$EOE\ntrailer"""
IBE_CSV="""obsjd,filtercode,field,ccdid,qid,filefracday,maglimit,seeing,ra1,dec1,ra2,dec2,ra3,dec3,ra4,dec4
2459123.6,zg,452,16,4,20201001600000,20.5,2.1,38.2,8.0,37.2,8.0,37.2,7.0,38.2,7.0
2459124.6,zr,452,16,4,20201002600000,20.4,2.3,38.2,8.0,37.2,8.0,37.2,7.0,38.2,7.0
2459124.7,zr,452,16,4,20201002700000,20.4,2.3,60.0,8.0,59.0,8.0,59.0,7.0,60.0,7.0
"""


def synthetic_fits(center, star_offset_arcsec=(0.,0.), mask=False):
    from astropy.io import fits
    from astropy.wcs import WCS
    n=260; w=WCS(naxis=2); w.wcs.crpix=[n/2+.5,n/2+.5]; w.wcs.cdelt=[-1.012/3600,1.012/3600]; w.wcs.crval=list(center); w.wcs.ctype=['RA---TAN','DEC--TAN']
    data=np.random.default_rng(1).normal(100,3,(n,n)).astype(np.float32)
    cx=n/2+star_offset_arcsec[0]/1.012; cy=n/2+star_offset_arcsec[1]/1.012
    yy,xx=np.mgrid[:n,:n]; data+=4000*np.exp(-((xx-cx)**2+(yy-cy)**2)/(2*1.2**2))
    header=w.to_header(); header.update(MAGZP=26.27,GAIN=6.2,SEEING=2.2,PIXSCALE=1.012,EXPTIME=30.,OBSMJD=59123.1,SATURATE=59000.,FILTER='ZTF_g')
    out=io.BytesIO(); fits.PrimaryHDU((np.zeros((n,n),dtype=np.int16) if mask else data),header=header).writeto(out); return out.getvalue()


def fake_download(url, *, params=None, limit=None, **kw):
    if 'horizons' in url: return json.dumps({'result':HORIZONS_TEXT}).encode()
    if 'ibe/search' in url: return IBE_CSV.encode()
    if 'mskimg' in url: return synthetic_fits((37.72,7.51),mask=True)
    if 'sciimg' in url: return synthetic_fits((37.72,7.51),(3.,-2.))
    if 'skybot' in url: return json.dumps([{'Num':'','Name':'2009 SD403','RA (hms)':'02 30 52.8','DEC (dms)':'+07 30 36.0','Err (arcsec)':'5.4'}]).encode()
    raise AssertionError(url)


def fake_horizons(identity, observations, observer='W84'):
    assert observer=='I41'
    return {'state':'complete','epochs':[{'exposure':o['exposure'],'ra':37.72,'dec':7.51,'sigma3_arcsec':4.3} for o in observations]}


def test_ephemeris_windows_and_images_follow_the_prediction(monkeypatch):
    monkeypatch.setattr(ztf,'download',fake_download); monkeypatch.setattr(ztf.jpl,'horizons',fake_horizons)
    rows=ztf.ephemeris('2009 SD403')
    assert len(rows)==3 and rows[0]['vmag']==19.8 and rows[0]['sigma3_arcsec']==4.301
    boxes=ztf.windows(rows); assert len(boxes)==1 and len(boxes[0]['rows'])==2
    found=ztf.images('2009 SD403',rows)
    assert [i['id'] for i in found]==['20201001600000_000452_zg_c16_q4','20201002600000_000452_zr_c16_q4']  # the third quadrant does not contain the prediction
    assert found[0]['predicted']['vmag']==19.8 and found[0]['band']=='g' and found[0]['url'].endswith('ztf_20201001600000_000452_zg_c16_o_q4_sciimg.fits')
    with pytest.raises(ArchiveError): ztf.clean('x'*40)


def test_cutout_measurement_finding_objects_and_multi_station_ades(tmp_path,monkeypatch):
    monkeypatch.setattr(ztf,'download',fake_download); monkeypatch.setattr(ztf.jpl,'horizons',fake_horizons)
    m,owner,job,path=setup(tmp_path)
    record=m.create(owner,ztf=' 2009  SD403')
    assert record['dataset']=='ztf-2009-sd403' and record['ztf']=={'designation':'2009 SD403'} and record['mode']=='images'
    with pytest.raises(ArchiveError): ztf_review.measure(path,'x',.5,.5)
    m._run(m.directory(owner,record['id']))
    saved=m.get(owner,record['id']); folder=m.directory(owner,record['id'])
    assert saved['state']=='ready' and saved['message'].startswith('2 ZTF images') and saved['result']['tracks']==[] and len(saved['result']['images'])==2
    first=saved['result']['images'][0]
    assert first['available'] and first['render']['width']==320 and ztf_review.preview(folder,first['id']).is_file()
    with pytest.raises(ArchiveError): ztf_review.finish(folder,'RVBA',owner)
    # The star sits 3″ west and 2″ south of the prediction; marking near it measures it.
    marks=ztf_review.measure(folder,first['id'],.5+3/320,.5+2/320)
    obs=marks[first['id']]
    assert obs['snr']>20 and abs(obs['mag']-(26.27-2.5*np.log10(obs['flux'])))<1e-6 and obs['band']=='g' and obs['station']=='I41'
    assert abs((obs['ra']-37.72)*3600*np.cos(np.radians(7.51))+3)<1 and abs((obs['dec']-7.51)*3600+2)<1  # resampled synthetic star, not a precision test
    second=saved['result']['images'][1]['id']
    ztf_review.measure(folder,second,.5+3/320,.5+2/320); ztf_review.skip(folder,second)
    with pytest.raises(ArchiveError): ztf_review.finish(folder,'RVBA',owner)
    ztf_review.measure(folder,second,.5+3/320,.5+2/320)
    finding=ztf_review.finish(folder,'RVBA',owner)
    track=finding['result']['track']
    assert finding['source']=='ZTF' and track['station']=='I41' and len(track['observations'])==2 and track['target']=='2009 SD403'
    assert track['catalog_status']=='catalog_match' and track['catalog_name']=='2009 SD403'
    listing=objects.listing(m,owner)
    assert listing[0]['key']=='known-2009_SD403' and listing[0]['sources']==['ZTF'] and listing[0]['mine'] and listing[0]['run_id'] is None
    detail=objects.detail(m,owner,'known-2009_SD403')
    assert detail['members'][0]['station']=='I41' and detail['members'][0]['ztf_job']==record['id'] and detail['members'][0]['run_id'] is None
    monkeypatch.setenv('EXOPLANET_WORLD_ASTEROID_ADMINS',owner)
    item=next(i for i in reports.listing(m,owner)['items'] if i['key']=='known-2009_SD403')
    assert item['station']=='I41' and item['catalogs'] and item['magnitudes']
    entries=[{'key':'a','designation':'2009 SD403','track_id':track['id'],'observations':track['observations'],'calibration':track['calibration'],'measurer':'J. Doe','station':'I41'},
             {'key':'b','designation':'250837','track_id':'c'*20,'observations':[{**track['observations'][0],'exposure':'exp0'}],'calibration':{'astrometric_catalog':['Gaia DR2'],'photometric_catalog':['Pan-STARRS1']},'measurer':'J. Doe','station':'W84'}]
    root=ET.fromstring(ades.document({'id':'abc','submitter':'J. Doe','observers':['ZTF','Trilling']},entries))
    blocks=root.findall('obsBlock')
    assert [b.findtext('obsContext/observatory/mpcCode') for b in blocks]==['I41','W84']
    assert blocks[0].findtext('obsContext/telescope/design')=='Schmidt' and blocks[0].findall('obsData/optical')[0].findtext('stn')=='I41' and blocks[0].findall('obsData/optical')[0].findtext('provID')=='2009 SD403'
    with pytest.raises(ArchiveError): ades.document({'id':'x','submitter':'K','observers':['Z']},[{**entries[0],'station':'ZZZ'}])
