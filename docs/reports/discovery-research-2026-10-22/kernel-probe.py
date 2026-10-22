#!/usr/bin/env python3
"""Same-grid BLS chunk-size experiment plus deterministic policy probes."""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1')
import json,pathlib,sys,time,statistics
import numpy as np
source,out=map(pathlib.Path,sys.argv[1:3])
sys.path.insert(0,str(source/'services/worker'))
from app.discovery import science,catalog_policy
tic='261136679'
fixture=json.loads((out/f'{tic}-inputs.json').read_text())
c=science.load_curve(out/f'{tic}.fits',fixture['product'],tic)
trend=science.detrend(c['time'],c['flux'],c['sector'],2.)
f,e=c['flux']/trend,c['error']/trend
keep=science.search_cadences(f)
t,f,e=science.bin_series(c['time'][keep],f[keep],e[keep])
span=float(np.ptp(c['time']));pmin=.5;pmax=min(15.,span/2)
cadence=np.median(np.diff(c['time']))
durations=np.unique(np.clip(np.array([1.,2.,3.,4.5,6.])/24,max(1/24,2*cadence),pmin*.35))
df=min(durations)/span**2*2
count=int(np.ceil((1/pmin-1/pmax)/df))+1
periods=1/np.linspace(1/pmax,1/pmin,max(100,count))
model=science.BoxLeastSquares(t,f,e)
reference=None;results={str(n):[] for n in [512,4096,len(periods)]};maxdiff=0.
for order in [[512,4096,len(periods)],[len(periods),512,4096],[4096,len(periods),512]]:
 for chunk in order:
  start=time.perf_counter()
  power=np.concatenate([model.power(periods[i:i+chunk],durations,objective='snr',oversample=10).power for i in range(0,len(periods),chunk)])
  results[str(chunk)].append(time.perf_counter()-start)
  if reference is None:reference=power.copy()
  maxdiff=max(maxdiff,float(np.max(np.abs(power-reference))))
  assert np.allclose(power,reference,rtol=0,atol=0)
signals=[{'source':'Confirmed','name':'synthetic known planet','period':5.,'epoch':2458000.,'disposition':'CP'}]
candidate={'period_days':10.,'epoch_bjd_tdb':2458002.,'matches':catalog_policy.period_matches(10.,signals),'vetting':{'status':'clear'}}
payload={'commit':'8ec6740d0a2d901ebcb8da2331fe6c6e148298d6','tic':tic,'scope':'First coarse peak search only; identical period/duration grid and corrected binned data; no progress I/O or local refinement; no detection-quality comparison.',
 'trial_periods':len(periods),'binned_points':len(t),'duration_hours':list(durations*24),'bls_chunk_results':{k:{'seconds':v,'median_seconds':statistics.median(v)} for k,v in results.items()},'max_absolute_power_difference':maxdiff,
 'catalog_identity_probe':{'known_period':5.,'known_epoch':2458000.,'candidate_period':10.,'candidate_epoch':2458002.,'catalog_class':catalog_policy.catalog_class(candidate['matches']),'followup_eligible':catalog_policy.followup_eligible(candidate)}}
(out/'kernel-probes.json').write_text(json.dumps(payload,indent=2))
print(json.dumps(payload,indent=2))
