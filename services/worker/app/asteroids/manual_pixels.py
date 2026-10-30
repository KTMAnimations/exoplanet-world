"""Human-guided measurements with the existing mask, registration and motion gates.

Clicks are seeds, never astrometric measurements. A failed measurement retains
its human flag for inspection; it is not converted into a negative classification.
"""
from pathlib import Path
import base64
import json
import math
import numpy as np
from astropy.time import Time
from astropy.wcs.utils import pixel_to_skycoord, skycoord_to_pixel
from astropy.coordinates import SkyCoord
import astropy.units as u
from .archive import ArchiveError
from . import fields, pixels, linker
from .browser_pixels import sky_marks
from ..rubin.storage import read_json, file_hash, digest


def centroid(frame, expected):
    x,y=skycoord_to_pixel(SkyCoord(expected[0]*u.deg,expected[1]*u.deg),frame['wcs'])
    x,y=float(x),float(y);radius=max(5,math.ceil(frame['fwhm']*2));ix,iy=round(x),round(y)
    if ix-radius<0 or iy-radius<0 or ix+radius>=frame['data'].shape[1] or iy+radius>=frame['data'].shape[0]: return None
    data=frame['data'][iy-radius:iy+radius+1,ix-radius:ix+radius+1]
    mask=frame['mask'][iy-radius:iy+radius+1,ix-radius:ix+radius+1]
    yy,xx=np.mgrid[-radius:radius+1,-radius:radius+1];rr=xx**2+yy**2
    outer=(rr>=(radius*.75)**2)&~mask&np.isfinite(data)
    if outer.sum()<16: return None
    background=float(np.median(data[outer]));noise=float(1.4826*np.median(np.abs(data[outer]-background)))
    if not math.isfinite(noise) or noise<=0: return None
    aperture=rr<=(frame['fwhm']*1.5)**2
    if np.any(mask[aperture]) or not np.all(np.isfinite(data[aperture])): return None
    residual=data-background;weights=np.where(aperture,np.maximum(residual-2*noise,0),0)
    if weights.sum()<=0: return None
    cx=ix+float((weights*xx).sum()/weights.sum());cy=iy+float((weights*yy).sum()/weights.sum())
    flux=float(residual[aperture].sum());gain=max(float(frame['header'].get('GAINA',1)),.1)
    snr=flux/math.sqrt(noise**2*aperture.sum()+max(flux,0)/gain)
    if snr<pixels.SETTINGS['min_snr'] or math.hypot(cx-x,cy-y)>frame['fwhm']*1.5: return None
    coord=pixel_to_skycoord(cx,cy,frame['wcs']).icrs
    scale=float(coord.separation(pixel_to_skycoord(cx+1,cy,frame['wcs']).icrs).arcsec)
    return {'id':digest([frame['id'],cx,cy])[:24],'exposure':frame['id'],'mjd_utc':frame['mjd_utc'],
            'ra':float(coord.ra.deg),'dec':float(coord.dec.deg),'x':cx,'y':cy,'snr':snr,'flux':flux,
            'uncertainty_arcsec':math.hypot(.3,frame['fwhm']*scale/(2.355*snr)),
            'exptime':frame['exptime'],'date_utc':Time(frame['mjd_utc'],format='mjd',scale='utc').isot+'Z','catalog_id':'','expname':frame['id']}


def analyze(encoded, flag_encoded, root, progress=lambda message:None):
    work=json.loads(encoded);flag=json.loads(flag_encoded);root=Path(root)
    if flag['method_sha256']!=file_hash(Path(__file__)): raise ArchiveError('Flag analysis tools changed; reload')
    marks=sky_marks(work,flag['marks']);marks.sort(key=lambda m:m['mjd_utc']);t0=marks[0]['mjd_utc']
    center=(work['search']['ra'],work['search']['dec'])
    points=linker.project([m['ra'] for m in marks],[m['dec'] for m in marks],center)
    times=np.array([(m['mjd_utc']-t0)*24 for m in marks]);model,_=linker.fit(times,points)
    # Convert the interpolated guide back through the exact preview TAN WCS.
    from astropy.wcs import WCS
    guide=WCS(naxis=2);guide.wcs.crpix=[1,1];guide.wcs.cdelt=[1/3600,1/3600];guide.wcs.crval=center;guide.wcs.ctype=['RA---TAN','DEC--TAN']
    files={f['archive_url']:(i,f) for i,f in enumerate(work['files'])}
    def staged(url,*args):
        i,record=files[url];path=root/f'input-{i}.fits.gz'
        if file_hash(path)!=record['stored_sha256']: raise ArchiveError('Source image checksum mismatch')
        return path,record['receipt']
    previous=fields.fetch;frames=[];groups=[];observations=[];failed=[]
    try:
        fields.fetch=staged
        included=[row for i,row in enumerate(work['rows']) if i not in flag.get('excluded_frames',[])]
        if len(included)<4:raise ArchiveError('Keep at least four frames for measurement')
        for index,row in enumerate(included):
            progress(f'Measuring marked motion {index+1} / {len(included)}')
            try:
                frame=fields.load_frame(row,work['search'],root/'guided-inputs')
                detections,_=pixels.detect(frame);groups.append(detections);frames.append(frame)
                xy=model[0]+model[1]*((frame['mjd_utc']-t0)*24)
                coord=pixel_to_skycoord(xy[0],xy[1],guide).icrs
                measured=centroid(frame,(float(coord.ra.deg),float(coord.dec.deg)))
                if measured: observations.append(measured)
                else: failed.append({'exposure':row['obs_id'],'reason':'Marked source did not pass signal, mask or centroid checks'})
            except (ArchiveError,ValueError) as error: failed.append({'exposure':row['obs_id'],'reason':str(error)})
    finally: fields.fetch=previous
    result={'excluded_exposures':[r['obs_id'] for i,r in enumerate(work['rows']) if i in flag.get('excluded_frames',[])],'method':'human-guided-centroid-v1','failed_exposures':failed,'source':'Human-guided measurements in calibrated DECam pixels','track':None}
    if len(observations)<4:
        return {**result,'reason':'Fewer than four reliable positions. Your marks are saved for further review.'}
    try: _,registration=pixels.moving_sources(groups,center)
    except ArchiveError as error:return {**result,'reason':str(error)}
    blind=[{k:o[k] for k in ('id','exposure','mjd_utc','ra','dec')} for o in observations]
    linked=linker.associate(blind,limits=pixels.LIMITS)
    if len(linked['tracks'])!=1:
        return {**result,'reason':'The marked source did not pass the motion-consistency checks. Your marks are retained.'}
    candidate=linked['tracks'][0];by_id={o['id']:o for o in observations}
    track={**candidate,'id':digest(candidate['detection_ids'])[:20],'observations':[by_id[i] for i in candidate['detection_ids']]}
    directory=root/'guided-result';pixels.render(track,{f['id']:f for f in frames},directory)
    manifest=read_json(directory/'images.json')
    return {**result,**registration,'track':track,'images':{'manifest':manifest,'frames':[base64.b64encode((directory/f'frame-{i}.png').read_bytes()).decode() for i in range(len(manifest['frames']))]}}
