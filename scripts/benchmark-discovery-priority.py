#!/usr/bin/env python3
"""Priority replay on real photons with fixed planet radii, not a sky yield model.

Forced-timing recoverability is a scheduling proxy. It cannot qualify a detector
or establish a field false-positive rate. Every fourth FIFO slot is preserved.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import sys

os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1')
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'services/worker'))


def ordering(items, scores):
    remaining=list(range(len(items))); ranked=sorted(remaining,key=lambda i:(-scores[i],i)); out=[]
    while remaining:
        index=min(remaining) if len(out)%4==3 else next(i for i in ranked if i in remaining)
        out.append(index);remaining.remove(index)
    return out


def main():
    import numpy as np
    import batman
    from app.discovery import science
    from discovery_yield.priority import sensitivity
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--manifest',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);args=p.parse_args()
    manifest=json.loads(args.manifest.read_text())
    items=sorted([i for i in manifest['inputs'] if i['partition']=='development'],
                 key=lambda i:hashlib.sha256(('priority-fifo-v1'+i['tic']).encode()).hexdigest())
    rows=[];old_scores=[];new_scores=[]
    for item in items:
        star=item['star'];n=len(item['products']);old=2*min(max(0,n-1),7)+(4 if 0<(star.get('radius') or 100)<=.8 else 0)
        proxy=sensitivity(star,n);old_scores.append(old);new_scores.append(old+(proxy['priority_bonus'] if proxy else 0))
        row={'tic':item['tic'],'pipeline':item['pipeline'],'old_score':old,'new_score':new_scores[-1],
             'sensitivity':proxy,'experiments':[]}
        mass,radius=star.get('mass'),star.get('radius')
        if not mass or not radius or not .05<=radius<=10:
            row['unavailable']='Measured stellar geometry unavailable';rows.append(row);continue
        curves=[]
        for saved in item['products']:
            path=Path(saved['path'])
            if hashlib.sha256(path.read_bytes()).hexdigest()!=saved['sha256']:raise ValueError('Changed input bytes')
            curves.append(science.load_curve(path,saved['product'],item['tic']))
        for period in (3.,10.):
            for earth_radii in (2.,4.):
                rp=earth_radii/(109.076*radius);axis=(2942.2062175044193*mass*period**2/(4*math.pi**2))**(1/3)/radius
                epoch=min(c['time'].min() for c in curves)+.37*period
                duration=period/math.pi*math.asin(math.sqrt(((1+rp)**2-.3**2)/(axis**2-.3**2)))
                params=batman.TransitParams();params.per,params.t0,params.rp,params.a=period,epoch,rp,axis
                params.inc,params.ecc,params.w=math.degrees(math.acos(.3/axis)),0.,90.
                params.u,params.limb_dark=[.3,.2],'quadratic'
                ts=[];fs=[];es=[];ss=[]
                for c in curves:
                    t=c['time'];model=batman.TransitModel(params,t,supersample_factor=7,exp_time=float(np.median(np.diff(t)))).light_curve(params)
                    ts.append(t);fs.append(c['flux']*model);es.append(c['error']);ss.append(c['sector'])
                t,f,e,sectors=map(np.concatenate,(ts,fs,es,ss));order=np.argsort(t);t,f,e,sectors=(a[order] for a in (t,f,e,sectors))
                # This is deliberately forced-timing photometric recoverability,
                # not a blind search. Both orderings use this identical table.
                mask=abs(science.phase(t,period,epoch))<duration
                trend=science.detrend(t,f,sectors,2.,mask)
                measured=science.vet_signal(t,f/trend,e/trend,sectors,period,epoch,duration,{'signals':[],'checks':[]})
                row['experiments'].append({'period':period,'radius_earth':earth_radii,'snr':measured['snr'],
                    'events':measured['transits'],'recoverable':(measured['snr'] or 0)>=10 and measured['transits']>=3})
        rows.append(row)
    old,new=ordering(items,old_scores),ordering(items,new_scores)
    endpoints=[]
    for budget in range(1,len(items)+1):
        endpoints.append({'stars':budget,
          'baseline_recoverable':sum(sum(e['recoverable'] for e in rows[i]['experiments']) for i in old[:budget]),
          'proposed_recoverable':sum(sum(e['recoverable'] for e in rows[i]['experiments']) for i in new[:budget])})
    result={'manifest_sha256':hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
            'script_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),'rows':rows,
            'baseline_order':[items[i]['tic'] for i in old],'proposed_order':[items[i]['tic'] for i in new],
            'budget_curve':endpoints,'interpretation':__doc__}
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(result,indent=2))
    print(json.dumps(endpoints))


if __name__=='__main__':main()
