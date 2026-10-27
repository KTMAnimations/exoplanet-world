"""One fixed blind ablation, not a production clipping or alert policy.

Select the deepest adequately sampled one-hour interval from initially
detrended photons, then compare original search with an omitted-interval search.
Reference ephemerides enter only post-search grading. No threshold sweep.
"""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MPLBACKEND='Agg')
import hashlib
import json
from pathlib import Path
import signal
import sys
import time

import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'services/worker'))
from app.discovery import science
from app.discovery.reports import json_numbers


def deepest_interval(t,y,error,width=1/24):
    left=np.searchsorted(t,t-width/2,'left');right=np.searchsorted(t,t+width/2,'right')
    w=1/error**2
    sw=np.r_[0,np.cumsum(w)];sy=np.r_[0,np.cumsum(w*y)]
    weights=sw[right]-sw[left]
    values=(sy[right]-sy[left])/weights
    expected=width/np.median(np.diff(t))
    valid=(right-left)>=max(6,.75*expected)
    if not valid.any():raise ValueError('No adequately sampled interval')
    best=int(np.argmin(np.where(valid,values,np.inf)))
    omit=(t>=t[best]-width/2)&(t<=t[best]+width/2)
    return omit,{'center_btjd':float(t[best]),'width_days':width,'weighted_flux':float(values[best]),'omitted_cadences':int(omit.sum())}


def run(folder,tic):
    plan=json.loads((folder/'plan.json').read_text());item=next(x for x in plan['items'] if x['tic']==tic)
    content=Path(item['path']).read_bytes();assert hashlib.sha256(content).hexdigest()==item['sha256']
    os.environ['EXOPLANET_WORLD_WORK_ROOT']=str((folder/'isolated-dip-runtime').resolve())
    curve=science.load_curve(Path(item['path']),item['product'],tic)
    trend=science.detrend(curve['time'],curve['flux'],curve['sector'],2.)
    omit,selection=deepest_interval(curve['time'],curve['flux']/trend,curve['error']/trend)
    selection['mask_sha256']=hashlib.sha256(omit.tobytes()).hexdigest()
    outputs={};started=time.monotonic()
    for name,keep in [('original',np.ones(len(omit),bool)),('omit_deepest_hour',~omit)]:
        filtered={k:v[keep] if isinstance(v,np.ndarray) else v.copy() if isinstance(v,dict) else v for k,v in curve.items()}
        filtered['metadata']['retained_cadences']=int(keep.sum())
        before=time.monotonic()
        result=science.search([filtered],{'signals':[],'checks':[]},
                              {'period_min':.5,'period_max':15.,'trend_days':2.,'mask_known':False,'reference_sectors':[item['sector']],'star':item['star']},lambda *_:None)
        # Preserve complete hypotheses and lane search policy, not large photon
        # arrays; original immutable FITS and omission mask identify both arms.
        outputs[name]={'seconds':time.monotonic()-before,'candidates':result['candidates'],
                       'analysis_lanes':result['analysis_lanes'],'cadences':result['cadences']}
    # All searches are now complete; join published references only for grading.
    audit=json.loads((folder/'timing-audit.json').read_text())
    grades=[]
    for row in audit['references']:
        if row['tic']!=tic:continue
        ref=row.get('published_reference',row['frozen_reference']);p=ref['period_days']
        matches={name:[c['rank'] for c in value['candidates'] if abs(c['period_days']/p-1)<=.001
                       and abs((c['epoch_btjd']-ref['epoch_btjd']+p/2)%p-p/2)<=ref['duration_hours']/24]
                 for name,value in outputs.items()}
        grades.append({'reference':ref,'matching_ranks':matches})
    return json_numbers({'scope':__doc__,'tic':tic,'input_sha256':item['sha256'],'selection':selection,
                         'elapsed_seconds':time.monotonic()-started,'arms':outputs,'grades':grades,
                         'limitations':'One diagnostic host. Omitting a real transit is possible; original arm retained. No covariance review or planet classification on altered photons. No independent recovery estimate.',
                         'script_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()})


if __name__=='__main__':
    def timeout(*_):raise TimeoutError('Ablation exceeded fixed 120-second wall budget')
    signal.signal(signal.SIGALRM,timeout);signal.alarm(120)
    print(json.dumps(run(Path(sys.argv[1]),sys.argv[2]),indent=2,allow_nan=False))
