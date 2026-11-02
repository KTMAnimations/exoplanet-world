"""Field viewing is independent of the detector and known-object service."""
import base64,gzip,io,json,sys
from pathlib import Path
import numpy as np
import pytest
from astropy.io import fits
from astropy.wcs import WCS
from PIL import Image
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.asteroids import browser_pixels,pixels,known
from app.asteroids.archive import ArchiveError
from app.rubin.storage import file_hash


def fixture(tmp_path):
 w=WCS(naxis=2);w.wcs.crpix=[64.5,64.5];w.wcs.cdelt=[-.001,.001];w.wcs.crval=[150.,3.];w.wcs.ctype=['RA---TAN','DEC--TAN']
 header=w.to_header();header.update(INSTRUME='decam',TIMESYS='UTC',WCSCAL='successful')
 header['DATE-OBS']='2024-03-04T00:00:00'
 y,x=np.mgrid[:128,:128];data=100.+x*.03+y*.05+400*np.exp(-((x-64)**2+(y-64)**2)/4)
 p=tmp_path/'input-0.fits.gz';fits.writeto(p,data,header)
 return {'rows':[{'obs_id':'frame','date_obs':header['DATE-OBS']}],'search':{'ra':150.,'dec':3.},
         'files':[{'row':0,'kind':'image','stored_sha256':file_hash(p),'receipt':{'sha256':'original'}}]}


def test_preview_uses_real_pixels_without_detection_masks_or_catalog_requests(tmp_path,monkeypatch):
 packet=fixture(tmp_path)
 monkeypatch.setattr(pixels,'run',lambda *a,**k:pytest.fail('Preview ran the detector'))
 monkeypatch.setattr(known,'cone',lambda *a,**k:pytest.fail('Preview checked the catalog'))
 result=json.loads(browser_pixels.preview(json.dumps(packet),0,tmp_path))
 steps=np.frombuffer(gzip.decompress(base64.b64decode(result['values'])),'<u2').reshape(768,768)
 shown=steps[steps>0]
 values=result['minimum']+(shown.astype(float)-1)/65534*(result['maximum']-result['minimum'])
 assert shown.size>768*768*.5 and 99<result['minimum']<result['auto_limits'][0]<result['auto_limits'][1]<result['maximum']<510
 assert abs(values.max()-result['maximum'])<1e-9 and values.std()>2
 # Rows run top to bottom on the sky grid: north up, so the +y gradient falls down the image.
 assert steps[:300][steps[:300]>0].mean()>steps[-300:][steps[-300:]>0].mean()
 assert result['source_sha256']=='original' and result['scale_arcsec_pixel']*768==360
 assert (tmp_path/'input-0.fits.gz').exists()  # Full-resolution science input retained.
 assert not (tmp_path/'result').exists()


def test_preview_rejects_changed_source_bytes(tmp_path):
 packet=fixture(tmp_path);packet['files'][0]['stored_sha256']='0'*64
 with pytest.raises(ArchiveError,match='checksum'):browser_pixels.preview(json.dumps(packet),0,tmp_path)
