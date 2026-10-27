"""Label-informed local depth diagnostic; never used for blind detection.

Compare unchanged production detrending with an optimistic trend that protects
published windows. Diagonal errors and event scatter are diagnostics, not a
search-significance calibration or an upper bound on discoverability.
"""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MPLBACKEND='Agg')
import hashlib
import json
from pathlib import Path
import sys
import time

import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'services/worker'))
from app.discovery.science import load_curve, detrend, phase


def depths(t, y, error, reference, other_mask):
    p,e,d=reference['period_days'],reference['epoch_btjd'],reference['duration_hours']/24
    ph=phase(t,p,e)
    cycles=np.rint((t-e)/p).astype(int)
    rows=[]
    for cycle in np.unique(cycles):
        inside=(cycles==cycle)&(abs(ph)<.4*d)&~other_mask
        outside=(cycles==cycle)&(abs(ph)>d)&(abs(ph)<2*d)&~other_mask
        if inside.sum()<3 or outside.sum()<6:continue
        wi,wo=1/error[inside]**2,1/error[outside]**2
        depth=float(np.average(y[outside],weights=wo)-np.average(y[inside],weights=wi))
        variance=float(1/wi.sum()+1/wo.sum())
        rows.append({'cycle':int(cycle),'depth':depth,'variance':variance,'in_cadences':int(inside.sum()),'out_cadences':int(outside.sum())})
    if not rows:return {'state':'insufficient_local_baseline','events':[]}
    values=np.array([r['depth'] for r in rows]);weights=1/np.array([r['variance'] for r in rows])
    mean=float(np.average(values,weights=weights));diagonal=float(1/np.sqrt(weights.sum()))
    # Unweighted event mean/scatter is a separate diagnostic; never mix that
    # uncertainty with the differently weighted depth numerator.
    event_error=float(np.std(values,ddof=1)/np.sqrt(len(values))) if len(values)>1 else None
    leave_one=[]
    if len(values)>1:
        for index in range(len(values)):
            keep=np.arange(len(values))!=index
            leave_one.append(float(np.average(values[keep],weights=weights[keep])*np.sqrt(weights[keep].sum())))
    return {'state':'measured','event_count':len(rows),'weighted_depth_ppm':mean*1e6,
            'diagonal_error_ppm':diagonal*1e6,'diagonal_snr':mean/diagonal,
            'unweighted_event_depth_ppm':float(values.mean())*1e6,
            'event_scatter_error_ppm':event_error*1e6 if event_error is not None else None,
            'median_event_depth_ppm':float(np.median(values))*1e6,
            'leave_one_event_out_diagonal_snr_min':min(leave_one) if leave_one else None,
            'leave_one_event_out_diagonal_snr_max':max(leave_one) if leave_one else None,
            'events':rows}


def run(folder):
    plan=json.loads((folder/'plan.json').read_text())
    audit=json.loads((folder/'timing-audit.json').read_text())
    rows=[];started=time.monotonic()
    for item in plan['items']:
        refs=[r for r in audit['references'] if r['tic']==item['tic']]
        if not refs:continue
        path=Path(item['path'])
        assert hashlib.sha256(path.read_bytes()).hexdigest()==item['sha256']
        curve=load_curve(path,item['product'],item['tic'])
        t,y,err=curve['time'],curve['flux'],curve['error']
        truths=[r.get('published_reference',r['frozen_reference']) for r in refs]
        windows=[abs(phase(t,r['period_days'],r['epoch_btjd']))<r['duration_hours']/24 for r in truths]
        protected=np.logical_or.reduce(windows)
        trends={'unprotected':detrend(t,y,curve['sector'],2.),
                'published_window_protected':detrend(t,y,curve['sector'],2.,protected)}
        for i,(entry,ref) in enumerate(zip(refs,truths)):
            other=np.logical_or.reduce([w for j,w in enumerate(windows) if j!=i]) if len(windows)>1 else np.zeros(len(t),bool)
            measures={name:depths(t,y/trend,err/trend,ref,other) for name,trend in trends.items()}
            rows.append({'tic':item['tic'],'name':ref['name'],'source_name':entry.get('source',{}).get('pl_name'),
                         'reference':ref,'input_sha256':item['sha256'],'current_outcome':entry.get('published_outcome',entry['frozen_outcome']),
                         'measurements':measures})
    return {'scope':__doc__,'limitations':'Uses published timing and partial companion references; no blind recovery claim. Local baselines and independent-cadence errors do not model all correlated noise. Do not compare these SNRs directly to blind-search false-alarm thresholds.',
            'elapsed_seconds':time.monotonic()-started,'rows':rows,
            'sha256':{name:hashlib.sha256((folder/name).read_bytes()).hexdigest() for name in ('plan.json','timing-audit.json')},
            'script_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}


if __name__=='__main__':print(json.dumps(run(Path(sys.argv[1])),indent=2,allow_nan=False))
