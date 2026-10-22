#!/usr/bin/env python3
"""Fixed, held-input pixel injection/control experiment; no population FPP claim.

Example:
 PYTHONPATH=services/worker python scripts/benchmark-discovery-pixels.py \
   --fits /tmp/cutout.fits --output /tmp/pixel-calibration --trials 20

The same real cutout receives on-target and displaced Gaussian transit sources;
unaltered shifted-ephemeris controls retain real instrumental correlations.
A synthetic Gaussian is deliberately not described as a measured TESS PRF.
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from scipy.ndimage import shift

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/worker'))
from app.discovery.source_attribution import localize, evaluate_source_attribution, POLICY
from app.discovery.science import phase
from app.discovery.reports import json_numbers
from app.discovery.source_models import fit_source_templates


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fits',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--trials',type=int,default=20)
    parser.add_argument('--seed',type=int,default=4417)
    parser.add_argument('--bin-minutes',type=float,default=0.,help='Optional declared time-bin averaging for high-cadence SPOC pixels')
    parser.add_argument('--injection-model',choices=['gaussian','empirical'],default='gaussian')
    args=parser.parse_args()
    if not 1 <= args.trials <= 1000: parser.error('--trials must be 1–1000')
    args.output.mkdir(parents=True,exist_ok=True)
    with fits.open(args.fits,memmap=False) as hdus:
        header,table=hdus[1].header,hdus[1].data
        if header.get('TIMESYS',hdus[0].header.get('TIMESYS')) != 'TDB': raise ValueError('TDB cutout required')
        times=np.asarray(table['TIME'],float)+header.get('BJDREFI',2457000)+header.get('BJDREFF',0)-2457000
        cube=np.asarray(table['FLUX'],float)
        quality=np.asarray(table['QUALITY'])
        sector=int(header.get('SECTOR',hdus[0].header.get('SECTOR',0)))
        sky_position=[hdus[0].header.get('RA_OBJ'),hdus[0].header.get('DEC_OBJ')]
        wcs_position=np.array(WCS(hdus[2].header).world_to_pixel_values(*sky_position)) if all(v is not None for v in sky_position) else None
    keep=np.isfinite(times)
    times,cube,valid=times[keep],cube[keep],quality[keep]==0
    if cube.ndim != 3 or min(cube.shape[1:]) < 9: raise ValueError('At least a 9x9 pixel stamp is required')
    crop_origin=[(cube.shape[2]-9)//2,(cube.shape[1]-9)//2]
    cube=cube[:,crop_origin[1]:crop_origin[1]+9,crop_origin[0]:crop_origin[0]+9]
    valid &= np.all(np.isfinite(cube),axis=(1,2))
    input_valid_cadences=int(valid.sum())
    if args.bin_minutes:
        if not 0 < args.bin_minutes <= 120: parser.error('--bin-minutes must be in (0,120]')
        times,cube=times[valid],cube[valid]
        index=np.floor((times-times.min())/(args.bin_minutes/1440)).astype(int)
        count=np.bincount(index);nonempty=count>0
        times=np.bincount(index,weights=times)[nonempty]/count[nonempty]
        cube=np.stack([np.bincount(index,weights=cube[:,y,x])[nonempty]/count[nonempty] for y in range(9) for x in range(9)],axis=1).reshape(-1,9,9)
        valid=np.ones(len(times),bool)
    if valid.sum()<500: raise ValueError('At least 500 usable pixel cadences required')
    rng=np.random.default_rng(args.seed)
    # Robust short-timescale scatter is used only to set injected amplitude.
    noise=float(np.nanmedian(np.nanmedian(abs(np.diff(cube[valid],axis=0)),axis=0))/.67448975/np.sqrt(2))
    yy,xx=np.indices((9,9));target=np.array([4.1,4.2]);offset=np.array([6.1,4.2])
    median_image=np.median(cube[valid],axis=0)
    empirical=None
    if args.injection_model=='empirical':
        if wcs_position is None: parser.error('Empirical injections require target WCS coordinates')
        target=wcs_position-np.array(crop_origin);offset=target+np.array([2.,0.])
        # A retained, background-subtracted local stellar image is a practical
        # empirical shape, not a deblended spacecraft PRF. Preserve this caveat.
        empirical=np.maximum(median_image-np.percentile(median_image,20),0)
        empirical*=np.exp(-((xx-target[0])**2+(yy-target[1])**2)/(2*2.**2))
        displaced=shift(empirical,[0,2.],order=1,mode='constant',cval=0,prefilter=False)
    pixel_noise=np.median(abs(np.diff(cube[valid],axis=0)),axis=0)/.67448975/np.sqrt(2)
    exposure_seconds=float(np.median(np.diff(times)[np.diff(times)>0])*86400)
    if empirical is not None:
        np.savez(args.output/'injection-templates.npz',target=empirical,offset=displaced,median_image=median_image,pixel_noise=pixel_noise)
    rows=[];start=time.monotonic()
    with (args.output/'cases.jsonl').open('w') as stream:
        for index in range(args.trials):
            p=float(rng.uniform(1.5,4.));epoch=float(times.min()+rng.uniform(0,p));duration=float(rng.uniform(3.,5.))
            candidate={'rank':1,'period_days':p,'epoch_btjd':epoch,'duration_hours':duration,'snr':20.,'transits':int(np.ptp(times)/p)}
            inside=abs(phase(times,p,epoch))<duration/48
            strength=[5.,15.,30.,100.][index%4]
            for label,position in [('on_target',target),('off_target',offset),('null',None)]:
                injected=cube.copy()
                amplitude=0.
                if position is not None:
                    if empirical is not None:
                        shape=empirical if label=='on_target' else displaced
                        amplitude=[.0002,.001,.005,.02][index%4]
                        if label=='off_target':
                            # Add a positive companion baseline and its shot
                            # noise before dimming it. Never subtract a deep
                            # fake star from pixels that contain no such flux.
                            companion_rng=np.random.default_rng(args.seed+100000+index)
                            injected+=shape+companion_rng.normal(size=injected.shape)*np.sqrt(shape/exposure_seconds)
                    else:
                        shape=np.exp(-((xx-position[0])**2+(yy-position[1])**2)/(2*.65**2))
                        amplitude=strength*noise/np.sqrt(max(1,int((inside&valid).sum()))*np.sum(shape**2))
                    injected-=inside[:,None,None]*amplitude*shape
                row={'trial':index,'kind':label,'bootstrap_seed':args.seed+index,'period_days':p,'epoch_btjd':epoch,'duration_hours':duration,'nominal_white_noise_snr':strength if position is not None else 0.,'pixel_amplitude':amplitude}
                if empirical is not None:
                    row['injected_fractional_depth']=amplitude
                    row['added_companion_baseline']=label=='off_target'
                    row['nominal_white_noise_snr']=float(amplitude*np.sqrt((inside&valid).sum()*np.sum((shape/np.maximum(pixel_noise,1e-12))**2))) if position is not None else 0.
                try:
                    summary=localize(times,injected,valid,candidate,seed=args.seed+index)
                    attribution=evaluate_source_attribution(summary,target,[{'source_id':'injected-offset','pixel':offset.tolist()}])
                    row['template_fit']=fit_source_templates(summary,target,[{'source_id':'injected-offset','pixel':offset.tolist()}],seed=args.seed+index)
                    row.update({key:summary[key] for key in ['centroid','centroid_covariance','event_count','bootstrap_valid','phase_control_tail_fraction','difference_strength']})
                    row.update(localization=attribution['localization'],status=attribution['status'],control_count=len(summary['control_strengths']))
                    if position is not None and summary['centroid'] is not None:
                        delta=np.asarray(summary['centroid'])-position
                        row['error_pixels']=float(np.linalg.norm(delta))
                        cov=summary['centroid_covariance']
                        if cov is not None and np.min(np.linalg.eigvalsh(cov))>0:
                            row['injected_position_mahalanobis2']=float(delta@np.linalg.inv(cov)@delta)
                except (ValueError,np.linalg.LinAlgError) as exc:
                    row.update(status='unavailable',reason=str(exc))
                row=json_numbers(row);rows.append(row);stream.write(json.dumps(row,sort_keys=True)+'\n');stream.flush()
    summary={'policy':POLICY,'input_fits':str(args.fits.resolve()),'input_sha256':hashlib.sha256(args.fits.read_bytes()).hexdigest(),
        'source_sha256':hashlib.sha256(Path(sys.modules['app.discovery.source_attribution'].__file__).read_bytes()).hexdigest(),
        'template_source_sha256':hashlib.sha256(Path(sys.modules['app.discovery.source_models'].__file__).read_bytes()).hexdigest(),
        'seed':args.seed,'trials_per_kind':args.trials,'sector':sector,'valid_cadences':int(valid.sum()),'input_valid_cadences':input_valid_cadences,
        'crop_origin_xy':crop_origin,'bin_minutes':args.bin_minutes,'seconds':time.monotonic()-start,
        'injection_prf':'Retained local stellar median image, background-subtracted and tapered at sigma2pixels; includes unresolved-blend and saturation limitations' if empirical is not None else 'Gaussian sigma=.65 pixel; not measured TESS PRF',
        'injection_model':args.injection_model,'depth_strata':[.0002,.001,.005,.02] if empirical is not None else None,
        'on_target_pixel':target.tolist(),'off_target_pixel':offset.tolist(),'actual_target_wcs_pixel':(wcs_position-np.array(crop_origin)).tolist() if wcs_position is not None else None,
        'uncertainty':'A single host/sector with reused noise. Cases are correlated. This engineering experiment cannot calibrate population false-positive rates, WCS errors or unresolved astrophysical blends. Gaussian model mismatch can bias centroid covariance coverage.',
        'groups':{}}
    for label in ['on_target','off_target','null']:
        group=[r for r in rows if r['kind']==label]
        errors=[r['error_pixels'] for r in group if r.get('error_pixels') is not None]
        covariance=[r['injected_position_mahalanobis2'] for r in group if r.get('injected_position_mahalanobis2') is not None]
        summary['groups'][label]={'count':len(group),'unresolved':sum(r['status']=='unresolved' for r in group),
            'template_preferred_counts':{name:sum(r.get('template_fit',{}).get('preferred_source')==name for r in group) for name in ['target','injected-offset',None]},
            'localization_counts':{name:sum(r.get('localization')==name for r in group) for name in ['consistent_with_target','possible_nearby_source','ambiguous','unavailable']},
            'phase_tail_at_most_005':sum(r.get('phase_control_tail_fraction') is not None and r['phase_control_tail_fraction']<=.05 for r in group),
            'median_error_pixels':float(np.median(errors)) if errors else None,'bootstrap_region_3sigma_covered':sum(v<=9 for v in covariance),'covariance_cases':len(covariance)}
    (args.output/'summary.json').write_text(json.dumps(json_numbers(summary),indent=2)+'\n')
    print(json.dumps(summary['groups'],indent=2));print('seconds',summary['seconds'])


if __name__=='__main__': main()
