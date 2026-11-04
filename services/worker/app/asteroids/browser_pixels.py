"""Device adapter: unchanged pixel detector, WCS checks and linker, staged I/O."""
from pathlib import Path
import base64
import gzip
import json
from . import fields,known
from .archive import ArchiveError
from ..rubin.storage import read_json, file_hash, digest

_pending = None
_work = None
_root = None


def preview(encoded, index, root):
    """Display real science pixels on a common sky grid; no source detection.

    These are unchecked field images, not measured or catalog-cleared objects.
    Native arrays are retained unchanged for the optional scientific pipeline.
    """
    work=json.loads(encoded)
    slot,source=next((i,f) for i,f in enumerate(work['files']) if f['row']==index and f['kind']=='image')
    result=render_preview(work,index,Path(root)/f'input-{slot}.fits.gz',source)
    return json.dumps({**result,'values':base64.b64encode(result['values']).decode()})


def render_preview(work, index, path, source):
    import numpy as np
    from astropy.time import Time
    from astropy.wcs import WCS
    from astropy.wcs.utils import pixel_to_skycoord,skycoord_to_pixel
    from scipy.ndimage import map_coordinates
    row=work['rows'][index]
    if file_hash(path)!=source['stored_sha256']: raise ArchiveError('Source image checksum mismatch')
    data,header,wcs=fields.read_image(path)
    if (str(header.get('INSTRUME','')).lower()!='decam' or str(header.get('WCSCAL','')).lower()!='successful'
        or str(header.get('TIMESYS','')).upper()!='UTC'
        or abs((Time(header['DATE-OBS'],scale='utc')-Time(row['date_obs'],scale='utc')).sec)>1):
        raise ArchiveError('The image coordinates or exposure time could not be verified')
    width=768; scale=360/width
    target=WCS(naxis=2);target.wcs.crpix=[(width+1)/2]*2;target.wcs.cdelt=[-scale/3600,scale/3600]
    target.wcs.crval=[work['search']['ra'],work['search']['dec']];target.wcs.ctype=['RA---TAN','DEC--TAN']
    yy,xx=np.mgrid[:width,:width]
    x,y=skycoord_to_pixel(pixel_to_skycoord(xx,yy,target).icrs,wcs)
    display=map_coordinates(data,[y,x],order=1,cval=np.nan,mode='constant')
    finite=display[np.isfinite(display)]
    if finite.size < width*width*.5: raise ArchiveError('Too little sky coverage to display this frame')
    lo,hi=np.percentile(finite,[5,99.7])
    if hi<=lo: raise ArchiveError('The image has no usable intensity range')
    # 16-bit steps across the finite range (0 marks no data) are far finer than
    # sky noise; the browser applies black and white levels.
    minimum,maximum=float(finite.min()),float(finite.max())
    shown=np.flipud(display)
    steps=np.where(np.isfinite(shown),np.round((shown-minimum)/(maximum-minimum)*65534)+1,0).astype('<u2')
    return {'index':index,'date_utc':row['date_obs'],'width':width,'scale_arcsec_pixel':scale,
            'minimum':minimum,'maximum':maximum,'auto_limits':[float(lo),float(hi)],'mean':float(finite.mean()),
            'values':gzip.compress(steps.tobytes(),6),'source_sha256':source['receipt']['sha256']}


def analyze(encoded, root, progress=lambda message:None):
    from . import pixels
    global _pending,_work,_root
    _work=json.loads(encoded); _root=Path(root)
    expected={name:file_hash(Path(__file__).with_name(name)) for name in ('pixels.py','fields.py','known.py','linker.py')}
    if expected != _work['implementation_sha256']: raise ArchiveError('Scientific source version differs from the supplied field')
    files={f['archive_url']:(i,f) for i,f in enumerate(_work['files'])}
    def staged(url,*args):
        i,record=files[url]; path=_root/f'input-{i}.fits.gz'
        if file_hash(path) != record['stored_sha256']: raise ArchiveError('Source image checksum mismatch')
        return path,record['receipt']
    def pending_catalog(*args): raise ArchiveError('Catalog check pending on this device')
    previous=(fields.fetch,pixels.metadata,pixels.cone)
    try:
        fields.fetch=staged; pixels.metadata=lambda *a:(_work['rows'],_work['selection']); pixels.cone=pending_catalog
        _pending=pixels.run(_work['search'],_root/'result',progress=progress)
    finally:
        fields.fetch,pixels.metadata,pixels.cone=previous
        for i in range(len(_work['files'])): (_root/f'input-{i}.fits.gz').unlink(missing_ok=True)
    return json.dumps({'tracks':len(_pending['tracks'])})


def finalize(encoded):
    if _pending is None: raise ArchiveError('Analyze the field before saving it')
    checks=json.loads(encoded); catalogs={c['exposure']:c['objects'] for c in checks if 'objects' in c}
    result={**_pending,'known_object_queries':[c['receipt'] for c in checks if 'objects' in c],
            'known_object_failures':[c for c in checks if 'objects' not in c],'execution':'browser'}
    result['tracks']=[{**t,**known.classify(t['observations'],catalogs)} for t in result['tracks']]
    images={}
    if _work['target']['kind']!='followup':
        for t in result['tracks']:
            # Ambiguous tracks may be cleared later by the JPL recheck; send their images too.
            if t['catalog_status'] not in {'unmatched','ambiguous'}: continue
            directory=_root/'result'/t['id']; manifest=read_json(directory/'images.json')
            images[t['id']]={'manifest':manifest,'frames':[base64.b64encode((directory/f'frame-{i}.png').read_bytes()).decode() for i in range(len(manifest['frames']))]}
    return json.dumps({'packet_sha256':_work['sha256'],'result':result,'images':images},allow_nan=False)


def sky_marks(work, marks):
    from astropy.time import Time
    from astropy.wcs import WCS
    from astropy.wcs.utils import pixel_to_skycoord
    wcs=WCS(naxis=2);wcs.wcs.crpix=[384.5,384.5];wcs.wcs.cdelt=[-360/768/3600,360/768/3600]
    wcs.wcs.crval=[work['search']['ra'],work['search']['dec']];wcs.wcs.ctype=['RA---TAN','DEC--TAN']
    output=[]
    for mark in marks:
        point=pixel_to_skycoord(mark['x']*768-.5,(1-mark['y'])*768-.5,wcs).icrs
        row=work['rows'][mark['index']]
        output.append({'exposure':row['obs_id'],'ra':float(point.ra.deg),'dec':float(point.dec.deg),
                       'mjd_utc':float(Time(row['date_obs'],scale='utc').mjd)+float(row['exptime'])/172800})
    return output


def preliminary():
    """Display-only motion suggestions before catalog matching or human decisions."""
    from astropy.wcs import WCS
    from astropy.coordinates import SkyCoord
    from astropy.wcs.utils import skycoord_to_pixel
    import astropy.units as u
    if _pending is None:raise ArchiveError('Check the images first')
    wcs=WCS(naxis=2);wcs.wcs.crpix=[384.5,384.5];wcs.wcs.cdelt=[-360/768/3600,360/768/3600]
    wcs.wcs.crval=[_work['search']['ra'],_work['search']['dec']];wcs.wcs.ctype=['RA---TAN','DEC--TAN']
    indices={r['obs_id']:i for i,r in enumerate(_work['rows'])};tracks=[]
    for track in _pending['tracks']:
        marks=[]
        for obs in track['observations']:
            x,y=skycoord_to_pixel(SkyCoord(obs['ra']*u.deg,obs['dec']*u.deg),wcs)
            x,y=(float(x)+.5)/768,1-(float(y)+.5)/768
            if 0<=x<=1 and 0<=y<=1:marks.append({'index':indices[obs['exposure']],'x':x,'y':y})
        if len(marks)>=4:tracks.append({'marks':marks})
    return json.dumps({'packet_sha256':_work['sha256'],'implementation_sha256':_work['implementation_sha256'],'tracks':tracks},allow_nan=False)
