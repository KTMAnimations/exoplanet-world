#!/usr/bin/env python3
"""Replay the frozen pixel pilot. Never equate injection recovery with sky completeness."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

import numpy as np
from astropy.coordinates import SkyCoord
import astropy.units as u
from astropy.wcs.utils import pixel_to_skycoord

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'services/worker'))
sys.path.insert(0,str(ROOT/'services/worker/tests'))
from app.asteroids import pixels
from app.rubin.storage import atomic_json, file_hash, now
from test_asteroid_pixels import frames, process


def injections():
    cases=[]; yy,xx=np.mgrid[:384,:384]
    for peak in (14,28,56,112):
        for rate in (10,35,80,140):
            fs,_=frames(motion=False,seed=20261028)
            truth=[]
            for i,f in enumerate(fs):
                x,y=100+i*rate/12/.263,202
                # Uniform motion integrated over the real 40-second exposure.
                for dt in np.linspace(-20,20,21):
                    cx=x+rate*dt/3600/.263
                    f['data']+=peak/21*np.exp(-((xx-cx)**2+(yy-y)**2)/(2*1.6**2))
                truth.append(pixel_to_skycoord(x,y,f['wcs']).icrs)
            result,measurements,_=process(fs)
            recovered=[]; errors=[]
            for track in result['tracks']:
                distances=[]
                for identity in track['detection_ids']:
                    m=measurements[identity]; i=int(m['exposure'][1:])
                    distances.append(float(truth[i].separation(SkyCoord(m['ra']*u.deg,m['dec']*u.deg)).arcsec))
                if max(distances)<1:
                    recovered.append(track); errors.extend(distances)
            cases.append({'peak_above_sky':peak,'sky_noise_sigma':5,'rate_arcsec_hour':rate,'exposure_seconds':40,
                          'recovered':bool(recovered),'false_tracks':len(result['tracks'])-len(recovered),
                          'astrometry_max_arcsec':max(errors) if errors else None})
    controls=[]
    for seed in (17,91,205):
        for label,options in [('static_noise',{'motion':False}),('cosmic_path',{'motion':False,'cosmic':True}),('masked_path',{'masked':True})]:
            result,_,_=process(frames(seed=seed,**options)[0])
            controls.append({'kind':label,'seed':seed,'false_tracks':len(result['tracks'])})
    return {'cases':cases,'recovered':sum(c['recovered'] for c in cases),'total':len(cases),
            'false_tracks':sum(c['false_tracks'] for c in cases),'controls':controls,
            'control_false_tracks':sum(c['false_tracks'] for c in controls)}


def score(result, expected):
    recovered=set(); residuals=[]; unresolved=[]
    for track in result['tracks']:
        matches=[]
        for truth in expected:
            distances=[]
            for obs in track['observations']:
                nearest=min(truth['observations'],key=lambda t:abs(t['mjd_utc']-obs['mjd_utc']))
                if abs(nearest['mjd_utc']-obs['mjd_utc'])*86400>1:break
                distances.append(float(SkyCoord(obs['ra']*u.deg,obs['dec']*u.deg).separation(
                    SkyCoord(nearest['ra']*u.deg,nearest['dec']*u.deg)).arcsec))
            if len(distances)==len(track['observations']) and max(distances)<1:
                matches.append(truth['catalog_id']);residuals.extend(distances)
        if len(matches)==1:recovered.add(matches[0])
        else:unresolved.append(track['id'])
    return {'eligible_catalog_objects':len(expected),'recovered_catalog_objects':len(recovered),
            'missed_catalog_ids':sorted({t['catalog_id'] for t in expected}-recovered),
            'accepted_tracks':len(result['tracks']),'unresolved_tracks':unresolved,
            'catalog_position_residual_p95_arcsec':float(np.percentile(residuals,95)) if residuals else None,
            'statuses':dict(Counter(t['catalog_status'] for t in result['tracks']))}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--plan',type=Path,default=ROOT/'docs/asteroids-pixel-pilot-plan.json')
    p.add_argument('--work',type=Path,default=ROOT/'runtime/asteroids-pixel-pilot')
    p.add_argument('--output',type=Path,default=ROOT/'docs/asteroids-pixel-pilot-v1.json')
    args=p.parse_args();plan=json.loads(args.plan.read_text())
    for name,sha in plan['implementation_sha256'].items():
        if file_hash(ROOT/name)!=sha:raise SystemExit(f'Frozen implementation changed: {name}; create a new labeled pilot version')
    receipt={'version':plan.get('version','decam-pixels-pilot-v1'),'created_at':now(),'plan_sha256':file_hash(args.plan),
             'implementation_sha256':plan['implementation_sha256'],'scope':plan['scope'],'fields':[]}
    for field in plan['fields']:
        path=args.work/field['id'];print('FIELD',field['id'],flush=True)
        try:
            result=pixels.run(field['search'],path,progress=lambda m:print(m,flush=True))
            atomic_json(path/'result.json',result)
            receipt['fields'].append({'id':field['id'],'search':field['search'],'failure':None,
                **score(result,field['expected']),'source':result['source'],'frames':result['field_manifest']['frames'],
                'failed_exposures':result['field_manifest']['failed_exposures'],'registration':result['registration'],
                'dependencies':result['dependencies']})
        except Exception as exc:
            receipt['fields'].append({'id':field['id'],'search':field['search'],'failure':str(exc),
                'eligible_catalog_objects':len(field['expected']),'recovered_catalog_objects':0,
                'missed_catalog_ids':[t['catalog_id'] for t in field['expected']]})
        atomic_json(args.output,receipt)
    receipt['injections']=injections()
    receipt['totals']={'eligible_catalog_objects':sum(f['eligible_catalog_objects'] for f in receipt['fields']),
        'recovered_catalog_objects':sum(f['recovered_catalog_objects'] for f in receipt['fields']),
        'failed_fields':sum(bool(f['failure']) for f in receipt['fields']),
        'unresolved_tracks':sum(len(f.get('unresolved_tracks',[])) for f in receipt['fields'])}
    atomic_json(args.output,receipt)
    print(json.dumps({'totals':receipt['totals'],'injection_recovered':receipt['injections']['recovered'],
                      'injection_total':receipt['injections']['total'],'control_false_tracks':receipt['injections']['control_false_tracks']},indent=2))


if __name__=='__main__':main()
