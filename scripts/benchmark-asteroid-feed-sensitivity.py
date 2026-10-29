#!/usr/bin/env python3
"""Fixed real-pixel injections for the archive feed; never publish planted data."""
import argparse
import json
from pathlib import Path
import sys
from itertools import product
import numpy as np
import astropy.units as u
from astropy.coordinates import SkyCoord
from astropy.wcs.utils import skycoord_to_pixel
from astropy.stats import mad_std
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'services/worker'));sys.path.insert(0,str(ROOT/'scripts'))
from app.asteroids import fields,pixels
from app.rubin.storage import atomic_json,digest,file_hash,now
# Reuse the independently documented matching/scoring rule from the earlier pilot.
import importlib.util
spec=importlib.util.spec_from_file_location('injections',ROOT/'scripts/benchmark-asteroid-pixel-injections.py');scoring=importlib.util.module_from_spec(spec);spec.loader.exec_module(scoring)
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--work',type=Path,default=ROOT/'runtime/asteroids-feed-opposition-pilot/field-001')
parser.add_argument('--output',type=Path,default=ROOT/'docs/asteroids-feed-sensitivity.json')
args=parser.parse_args()
search={'date':'2024-03-04','ra':150.158,'dec':2.36012}
plan={'search':search,'settings':dict(pixels.SETTINGS),'implementation_sha256':{name:file_hash(ROOT/'services/worker/app/asteroids'/name) for name in ['pixels.py','fields.py','linker.py']},'script_sha256':file_hash(Path(__file__)),
      'peaks_sigma':[5,7,10],'rates_arcsec_hour':[10,35,80,140],'offsets_arcsec':[[-45,-45],[-45,45],[45,-45],[45,45]],
      'poisson_seed':20261029,'scope':'Development sensitivity experiment on one real 2024 field. Every miss and unexplained extra track counts. This is not survey-wide completeness or a calibrated false-positive rate.'}
report={'created_at':now(),'plan':plan,'plan_sha256':digest(plan),'cases':[],'controls':[]};atomic_json(args.output,report)
rows,_=fields.metadata(search,args.work/'metadata');original=[fields.load_frame(r,search,args.work/'fields') for r in rows]
center=(search['ra'],search['dec']);baseline=scoring.measure(original,center)
truths=[{o['exposure']:SkyCoord(o['ra']*u.deg,o['dec']*u.deg) for o in t} for t in baseline]
report['baseline_tracks']=len(baseline);report['source_frames']=[f['provenance'] for f in original]
for east,north,peak,rate in product([-45,45],[-45,45],[5,7,10],[10,35,80,140]):
    rng=np.random.default_rng(20261029+peak*1000+rate+east+north);injected=[];truth={};masked=0;outside=0
    for f in original:
        image={**f,'data':f['data'].copy()};elapsed=(f['mjd_utc']-original[0]['mjd_utc'])*24
        def location(hour):return SkyCoord(center[0]*u.deg,center[1]*u.deg).spherical_offsets_by((east+rate*hour)*u.arcsec,north*u.arcsec)
        c=location(elapsed);truth[f['id']]=c;x,y=skycoord_to_pixel(c,f['wcs']);ix,iy=round(float(x)),round(float(y))
        radius=int(np.ceil(4*f['fwhm']+rate*f['exptime']/3600/.25));x0,x1=max(0,ix-radius),min(f['data'].shape[1],ix+radius+1);y0,y1=max(0,iy-radius),min(f['data'].shape[0],iy+radius+1)
        outside+=int(not (0<=ix<f['data'].shape[1] and 0<=iy<f['data'].shape[0]))
        if x1<=x0 or y1<=y0:
            injected.append(image);continue
        yy,xx=np.mgrid[y0:y1,x0:x1];model=np.zeros(xx.shape)
        sigma=float(mad_std(f['data'][~f['mask']],ignore_nan=True));gain=max(.1,float(f['header'].get('GAINA',1)))
        for dt in np.linspace(-f['exptime']/2,f['exptime']/2,21):
            cx,cy=skycoord_to_pixel(location(elapsed+dt/3600),f['wcs']);model+=peak*sigma/21*np.exp(-((xx-cx)**2+(yy-cy)**2)/(2*(f['fwhm']/2.355)**2))
        image['data'][y0:y1,x0:x1]+=rng.poisson(model*gain)/gain;injected.append(image)
        masked+=int(f['mask'][max(0,iy-4):iy+5,max(0,ix-4):ix+5].any())
    recovered=False;extras=0;errors=[]
    for t in scoring.measure(injected,center):
        match,err=scoring.same_track(t,truth)
        if match:recovered=True;errors+=err
        elif not any(scoring.same_track(t,old)[0] for old in truths):extras+=1
    case={'peak_sigma':peak,'rate_arcsec_hour':rate,'offset_arcsec':[east,north],'recovered':recovered,'extra_tracks':extras,'masked_epochs':masked,'outside_epochs':outside,'astrometry_p95_arcsec':float(np.percentile(errors,95)) if errors else None}
    report['cases'].append(case);atomic_json(args.output,report);print(case,flush=True)
for seed in [761,877,997,1103,1217,1301,1427,1523]:
    order=np.random.default_rng(seed).permutation(len(original))
    shuffled=[{**f,'mjd_utc':original[order[i]]['mjd_utc']} for i,f in enumerate(original)]
    report['controls'].append({'timestamp_permutation':order.tolist(),'false_tracks':len(scoring.measure(shuffled,center))})
report['totals']={'injected':len(report['cases']),'recovered':sum(c['recovered'] for c in report['cases']),'extra_tracks':sum(c['extra_tracks'] for c in report['cases']),'control_false_tracks':sum(c['false_tracks'] for c in report['controls'])}
atomic_json(args.output,report);print(report['totals'],flush=True)
