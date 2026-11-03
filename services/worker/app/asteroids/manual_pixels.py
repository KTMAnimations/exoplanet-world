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


# A reviewer's track across four or more frames is already strong evidence, so
# guided measurements accept a lower per-frame floor than blind detection.
GUIDED_MIN_SNR = 5.0
# Preview clicks are good to about an arcsecond; recentre within one FWHM of the guide.
SEARCH_FWHM = 1.0


def recentre(frame, x, y, search):
    """Brightest PSF-smoothed peak within `search` pixels of (x, y), else (x, y) itself."""
    from scipy.ndimage import gaussian_filter
    sigma=frame['fwhm']/2.355;pad=math.ceil(search+3*sigma);ix,iy=round(x),round(y)
    y0,y1,x0,x1=iy-pad,iy+pad+1,ix-pad,ix+pad+1
    if y0<0 or x0<0 or y1>frame['data'].shape[0] or x1>frame['data'].shape[1]: return x,y
    data=frame['data'][y0:y1,x0:x1];bad=frame['mask'][y0:y1,x0:x1]|~np.isfinite(data)
    if bad.all(): return x,y
    background=float(np.median(data[~bad]))
    smooth=gaussian_filter(np.where(bad,background,data)-background,sigma)
    yy,xx=np.mgrid[y0:y1,x0:x1]
    smooth=np.where(((xx-x)**2+(yy-y)**2<=search**2)&~bad,smooth,-np.inf)
    k=np.unravel_index(int(np.argmax(smooth)),smooth.shape)
    return (float(xx[k]),float(yy[k])) if np.isfinite(smooth[k]) and smooth[k]>0 else (x,y)


def measure(frame, expected, *, min_snr=GUIDED_MIN_SNR):
    """Aperture centroid beside a reviewer's guide: (measurement, None) or (None, reason)."""
    x,y=skycoord_to_pixel(SkyCoord(expected[0]*u.deg,expected[1]*u.deg),frame['wcs'])
    x,y=float(x),float(y);fwhm=frame['fwhm'];radius=max(5,math.ceil(fwhm*2))
    sx,sy=recentre(frame,x,y,fwhm*SEARCH_FWHM);ix,iy=round(sx),round(sy)
    if ix-radius<0 or iy-radius<0 or ix+radius>=frame['data'].shape[1] or iy+radius>=frame['data'].shape[0]: return None,'Too close to the image edge'
    data=frame['data'][iy-radius:iy+radius+1,ix-radius:ix+radius+1]
    mask=frame['mask'][iy-radius:iy+radius+1,ix-radius:ix+radius+1]
    yy,xx=np.mgrid[-radius:radius+1,-radius:radius+1];rr=xx**2+yy**2
    outer=(rr>=(radius*.75)**2)&~mask&np.isfinite(data)
    if outer.sum()<16: return None,'Too few clean background pixels around the position'
    background=float(np.median(data[outer]));noise=float(1.4826*np.median(np.abs(data[outer]-background)))
    if not math.isfinite(noise) or noise<=0: return None,'Background noise could not be estimated'
    aperture=rr<=(fwhm*1.5)**2
    if np.any(mask[aperture]) or not np.all(np.isfinite(data[aperture])): return None,'Masked or invalid pixels inside the aperture'
    residual=data-background;weights=np.where(aperture,np.maximum(residual-2*noise,0),0)
    if weights.sum()<=0: return None,'No signal above the background'
    cx=ix+float((weights*xx).sum()/weights.sum());cy=iy+float((weights*yy).sum()/weights.sum())
    flux=float(residual[aperture].sum());gain=max(float(frame['header'].get('GAINA',1)),.1)
    snr=flux/math.sqrt(noise**2*aperture.sum()+max(flux,0)/gain)
    if snr<min_snr: return None,f'Signal {snr:.1f} sigma, below the {min_snr:g} sigma floor'
    if math.hypot(cx-x,cy-y)>fwhm*(SEARCH_FWHM+1.5): return None,'Centroid moved away from the marked track'
    coord=pixel_to_skycoord(cx,cy,frame['wcs']).icrs
    scale=float(coord.separation(pixel_to_skycoord(cx+1,cy,frame['wcs']).icrs).arcsec)
    return {'id':digest([frame['id'],cx,cy])[:24],'exposure':frame['id'],'mjd_utc':frame['mjd_utc'],
            'ra':float(coord.ra.deg),'dec':float(coord.dec.deg),'x':cx,'y':cy,'snr':snr,'flux':flux,
            'uncertainty_arcsec':math.hypot(.3,frame['fwhm']*scale/(2.355*snr)),
            'exptime':frame['exptime'],'date_utc':Time(frame['mjd_utc'],format='mjd',scale='utc').isot+'Z','catalog_id':'','expname':frame['id']},None


def centroid(frame, expected, **limits):
    return measure(frame, expected, **limits)[0]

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
                measured,reason=measure(frame,(float(coord.ra.deg),float(coord.dec.deg)))
                if measured: observations.append(measured)
                else: failed.append({'exposure':row['obs_id'],'reason':reason})
            except (ArchiveError,ValueError) as error: failed.append({'exposure':row['obs_id'],'reason':str(error)})
    finally: fields.fetch=previous
    result={'excluded_exposures':[r['obs_id'] for i,r in enumerate(work['rows']) if i in flag.get('excluded_frames',[])],'method':'human-guided-centroid-v2','failed_exposures':failed,'source':'Human-guided measurements in calibrated DECam pixels','track':None}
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
