import os
for name in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS'):os.environ[name]='1'
os.environ['EXORELAY_WORK_ROOT']='/tmp/exorelay-multisector-smoke/weak-runtime'
import sys,json,time,hashlib
from pathlib import Path
sys.path.insert(0,'/Users/samuelscheffler/exorelay/services/worker')
import numpy as np
from astropy.modeling.models import Trapezoid1D
from app.discovery.science import load_curve,search,phase
base=Path('/tmp/exorelay-multisector-smoke');plan=json.loads((base/'weak-injection-plan.json').read_text());inputs=json.loads((base/'inputs.json').read_text());curves=[]
for item in inputs:
 if item['sector'] not in plan['input_sectors']:continue
 product={**item['product'],'obsid':None};curves.append(load_curve(Path(item['path']),product,'259377017'))
refs=json.loads((base/'known-reference.json').read_text())
known={'signals':[{'source':'Confirmed-reference-for-residual-mask','name':r['pl_name'],'period':r['pl_orbper'],'epoch':r['pl_tranmid'],'duration_hours':r['pl_trandur'],'time_reference':'BJD_unspecified'} for r in refs],'checks':[]}
p=plan['period_days'];epoch=float(curves[0]['time'].min()+.71);duration=plan['duration_hours']/24
results=[]
with (base/'weak-cases.jsonl').open('w') as stream:
 for depth in plan['depths_ppm']:
  injected=[]
  for original in curves:
   shape=Trapezoid1D.evaluate(phase(original['time'],p,epoch),1.,0.,duration*.6,1/(duration*.2))
   injected.append({**original,'flux':original['flux']*(1-depth/1e6*shape),'raw':original['raw']*(1-depth/1e6*shape),'metadata':{**original['metadata'],'injection':{'period_days':p,'epoch_btjd':epoch,'duration_hours':duration*24,'depth_ppm':depth}}})
  for label,selected in [(f'sector{int(c["sector"][0])}',[c]) for c in injected]+[('combined',injected)]:
   options={**plan['search'],'reference_sectors':[int(selected[0]['sector'][0])]}
   started=time.monotonic();answer=search(selected,known,options,lambda *_:None);seconds=time.monotonic()-started
   candidates=[{k:c.get(k) for k in ['rank','analysis_lane','period_days','epoch_btjd','duration_hours','snr','transits']} for c in answer['candidates']]
   for c in candidates:
    c['period_error_fraction']=abs(c['period_days']/p-1);c['epoch_error_hours']=abs(float(phase(np.array([c['epoch_btjd']]),p,epoch)[0]))*24
    c['recovered_injection']=depth>0 and c['period_error_fraction']<=.001 and c['epoch_error_hours']<=plan['duration_hours']/2 and (c['snr'] or 0)>=7 and c['transits']>=2
   row={'depth_ppm':depth,'arm':label,'seconds':seconds,'recovered':any(c['recovered_injection'] for c in candidates),'candidates':candidates,'coverage':answer['initial_coverage'],'trial_periods':answer['trial_periods']}
   stream.write(json.dumps(row)+'\n');stream.flush();results.append(row);print(depth,label,row['recovered'],round(seconds,2),flush=True)
summary={'plan':plan,'plan_sha256':hashlib.sha256((base/'weak-injection-plan.json').read_bytes()).hexdigest(),'epoch_btjd':epoch,'inputs':inputs,'results':results}
(base/'weak-summary.json').write_text(json.dumps(summary,indent=2))
