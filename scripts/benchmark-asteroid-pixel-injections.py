#!/usr/bin/env python3
"""Fixed injections into real DECam pixels; report every miss and extra track."""
import argparse
import json
from itertools import product
from pathlib import Path
import sys

import astropy.units as u
from astropy.coordinates import SkyCoord
from astropy.wcs.utils import skycoord_to_pixel
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'services/worker'))
from app.asteroids import fields,pixels
from app.rubin.storage import atomic_json,digest,file_hash,now


NOTES={3:'v3 freezes decam-pixels-v3: a 4-sigma peak threshold and a stationary filter that needs matches across most of the night.',
       4:'v4 freezes decam-pixels-v4: track measurements that sit on a fixed source are dropped before relinking. Same grid as v3.'}


def measure(fs,center):
    groups=[pixels.detect(f)[0] for f in fs]
    moving,_=pixels.moving_sources(groups,center)
    _,tracks=pixels.link(moving,fs)
    by_id={s['id']:s for s in moving}
    return [[by_id[i] for i in track['detection_ids']] for track in tracks]


def same_track(track,truth):
    errors=[]
    for obs in track:
        if obs['exposure'] not in truth:return False,[]
        c=truth[obs['exposure']]
        errors.append(float(SkyCoord(obs['ra']*u.deg,obs['dec']*u.deg).separation(c).arcsec))
    return len(errors)>=4 and max(errors)<1,errors


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version',type=int,default=2,help='2 reproduces the frozen October plan; 3 adds slower rates and a 4-sigma peak; 4 freezes the fixed-source track check')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    args.output=args.output or ROOT/f'docs/asteroids-pixel-real-injections-v{args.version}.json'
    plan_file=ROOT/f'docs/asteroids-pixel-pilot-v{args.version}-plan.json'
    if args.version>=3 and not plan_file.exists():
        previous=json.loads((ROOT/'docs/asteroids-pixel-pilot-v2-plan.json').read_text())
        atomic_json(plan_file,{**previous,'created_at':now(),'implementation_sha256':{path:file_hash(ROOT/path) for path in previous['implementation_sha256']},
                               'note':NOTES[args.version]})
    frozen=json.loads(plan_file.read_text())
    for path,sha in frozen['implementation_sha256'].items():
        if file_hash(ROOT/path)!=sha:raise SystemExit('Frozen implementation changed: '+path)
    field=frozen['fields'][0]
    peaks,rates=([5,10,20],[10,35,80,140]) if args.version==2 else ([4,5,10,20],[10,15,20,35,80,140])
    plan={'field':field['search'],'implementation_sha256':frozen['implementation_sha256'],
          'script_sha256':file_hash(Path(__file__)),'peak_sky_sigma':peaks,'rates_arcsec_hour':rates,
          'offsets_east_north_arcsec':[[-45,-45],[-45,45],[45,-45],[45,45]],'exposure_integration_samples':21,
          'photon_noise':'Poisson electrons using GAINA; seed = 20261028 + peak_sky_sigma*1000 + rate',
          'scope':'Fixed Gaussian PSF injections with photon noise, trailed during each real exposure, added to native calibrated pixels with original quality masks. v2 declares four grid positions after v1 revealed a blend at its single fixed position. v1 misses are preserved; no detector or linker thresholds changed. This is a development sensitivity experiment on one field, not survey-wide completeness. Unexplained extra tracks count conservatively as false. Timestamp permutations are negative controls, not new observations.'}
    report={'created_at':now(),'plan':plan,'plan_sha256':digest(plan),'cases':[],'controls':[]}
    atomic_json(args.output,report)  # persist plan before examining outcomes
    path=ROOT/'runtime/asteroids-pixel-pilot-v2'/field['id']
    rows,selection=fields.metadata(field['search'],path/'metadata')
    original=[fields.load_frame(row,field['search'],path/'fields') for row in rows]
    center=(field['search']['ra'],field['search']['dec'])
    baseline=measure(original,center)
    baseline_truth=[{o['exposure']:SkyCoord(o['ra']*u.deg,o['dec']*u.deg) for o in t} for t in baseline]
    report['source_frames']=[f['provenance'] for f in original];report['baseline_tracks']=len(baseline)
    for east,north in plan['offsets_east_north_arcsec']:
        for sigma,rate in product(plan['peak_sky_sigma'],plan['rates_arcsec_hour']):
            rng=np.random.default_rng(20261028+sigma*1000+rate)
            fs=[];truth={};masked_epochs=0
            for f in original:
                frame={**f,'data':f['data'].copy()}
                elapsed=(f['mjd_utc']-original[0]['mjd_utc'])*24
                def location(hour):
                    return SkyCoord(center[0]*u.deg,center[1]*u.deg).spherical_offsets_by((east+rate*hour)*u.arcsec,north*u.arcsec)
                point=location(elapsed);truth[f['id']]=point
                x,y=skycoord_to_pixel(point,f['wcs']);ix,iy=round(float(x)),round(float(y))
                radius=int(np.ceil(4*f['fwhm']+rate*f['exptime']/3600/.25))
                x0,x1=max(0,ix-radius),min(f['data'].shape[1],ix+radius+1)
                y0,y1=max(0,iy-radius),min(f['data'].shape[0],iy+radius+1)
                yy,xx=np.mgrid[y0:y1,x0:x1]
                masked_epochs+=int(f['mask'][max(0,iy-4):iy+5,max(0,ix-4):ix+5].any())
                peak=sigma*float(f['header']['SKYSIGMA'])
                model=np.zeros(xx.shape,dtype=float)
                for dt in np.linspace(-f['exptime']/2,f['exptime']/2,21):
                    cx,cy=skycoord_to_pixel(location(elapsed+dt/3600),f['wcs'])
                    model+=peak/21*np.exp(-((xx-cx)**2+(yy-cy)**2)/(2*(f['fwhm']/2.355)**2))
                gain=float(f['header']['GAINA'])
                frame['data'][y0:y1,x0:x1]+=rng.poisson(model*gain)/gain
                fs.append(frame)
            tracks=measure(fs,center);recovered=False;extras=0;errors=[]
            for track in tracks:
                matched,residuals=same_track(track,truth)
                if matched:recovered=True;errors.extend(residuals)
                elif not any(same_track(track,t)[0] for t in baseline_truth):extras+=1
            report['cases'].append({'peak_sky_sigma':sigma,'rate_arcsec_hour':rate,'recovered':recovered,
                'offset_east_north_arcsec':[east,north],
                'masked_epochs':masked_epochs,'extra_tracks':extras,'astrometry_p95_arcsec':float(np.percentile(errors,95)) if errors else None})
            atomic_json(args.output,report);print(report['cases'][-1],flush=True)
    for order in ([0,2,4,1,3],[3,0,4,2,1]):
        fs=[{**f,'mjd_utc':original[order[i]]['mjd_utc']} for i,f in enumerate(original)]
        tracks=measure(fs,center)
        report['controls'].append({'timestamp_permutation':order,'false_tracks':len(tracks)})
    report['totals']={'injected':len(report['cases']),'recovered':sum(c['recovered'] for c in report['cases']),
                      'extra_tracks':sum(c['extra_tracks'] for c in report['cases']),
                      'control_false_tracks':sum(c['false_tracks'] for c in report['controls'])}
    atomic_json(args.output,report);print(report['totals'],flush=True)


if __name__=='__main__':main()
