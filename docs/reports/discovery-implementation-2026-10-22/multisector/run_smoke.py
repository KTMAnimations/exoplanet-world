import os
for name in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS'):os.environ[name]='1'
os.environ['EXORELAY_WORK_ROOT']='/tmp/exorelay-multisector-smoke/runtime'
import sys,json,time,hashlib
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,'/Users/samuelscheffler/exorelay/services/worker')
from app.discovery import process,followup,joint
from app.discovery.reports import build_reports
from app.discovery.cadence import read_curve
from app.discovery.catalog_policy import followup_eligible
base=Path('/tmp/exorelay-multisector-smoke');out=base/'main-job';out.mkdir(exist_ok=True)
inputs=json.loads((base/'inputs.json').read_text())
for item in inputs:item['product']['obsid']=None
products=[i['product'] for i in inputs if i['sector'] in [3,4,5]]
lookup={i['product']['dataURL']:Path(i['path']) for i in inputs}
star={'ra':68.4155009405299,'dec':-51.9562322933249,'teff':3506.,'logg':4.872,'radius':.38,'mass':.386,'metallicity':-.17,'teff_error':70.,'radius_error':.008,'mass_error':.008,'gaia_id':'4781196115469953024','gaia_release':'Gaia DR2','metadata_source':'Saved NASA pscomppars stellar reference; not a live TIC query'}
request={'targets':['259377017'],'sectors':[3],'source':'SPOC','period_min':.5,'period_max':15.,'trend_days':2.,'mask_known':False,'products':[products[0]],'combined_search':True,'owner':'research','id':'multisector-smoke'}
(out/'job.json').write_text(json.dumps(request,indent=2))
timings={};start=time.monotonic()
with patch.object(process,'star_details',return_value={'259377017':star}),patch.object(process,'select_manifest_products',return_value=[products[0]]),patch.object(process,'host_products',return_value=products),patch.object(process,'prefetch_products',side_effect=lambda values:[lookup[p['dataURL']] for p in values]),patch.object(process,'known_signals',return_value={'signals':[],'checks':[],'catalog_blinded':True}),patch.object(process,'finish_tce_checks',side_effect=lambda *args:None):
 process.main(out)
timings['main_seconds']=time.monotonic()-start
print('main',timings['main_seconds'],(out/'outcome.json').read_text(),flush=True)
result=json.loads((out/'result-259377017.json').read_text());original_metrics=json.dumps([c.get('vetting',{}).get('metrics') for c in result['candidates']],sort_keys=True)
held=next(i for i in inputs if i['sector']==30);start=time.monotonic()
with patch.object(followup,'select_products',return_value=[held['product']]),patch.object(followup,'download_product',return_value=Path(held['path'])):
 followup.check_other_sectors(out,result,sectors=[30])
timings['followup_seconds']=time.monotonic()-start
start=time.monotonic();joint.add_joint_report(out,result);timings['joint_seconds']=time.monotonic()-start
print('followup',result['followup']['status'],'joint',len(result['followup'].get('joint',{}).get('signals',[])),flush=True)
start=time.monotonic();build_reports(out,result,render=True,vet=False);joint.render_joint_figures(out,result);timings['render_seconds']=time.monotonic()-start
unchanged=original_metrics==json.dumps([c.get('vetting',{}).get('metrics') for c in result['candidates']],sort_keys=True)
result['smoke_metadata']={'catalog_blinded':True,'external_adapters':'Frozen official S3 products and saved NASA stellar metadata; catalog adapters intentionally blinded; all numerical search/vetting/followup/render routines are production implementations','metrics_unchanged_by_lazy_render':unchanged}
(out/'result-259377017.json').write_text(json.dumps(result,indent=2,allow_nan=False))
summary={'inputs':inputs,'timings':timings,'initial_coverage':result['initial_coverage'],'reference_covered_sectors':result['reference_covered_sectors'],'enhanced_covered_sectors':result['enhanced_covered_sectors'],'cadences':len(read_curve(out,'259377017')),'metrics_unchanged_by_lazy_render':unchanged,'figure_files':sorted(p.name for p in out.glob('figure-*.png')),'candidates':[{k:c.get(k) for k in ['rank','analysis_lane','period_days','epoch_btjd','duration_hours','snr','transits']}|{'vetting_status':c.get('vetting',{}).get('status'),'eligible':followup_eligible(c)} for c in result['candidates']],'followup_status':result['followup']['status'],'joint':[{'rank':v['rank'],'status':v['status'],'sectors':v.get('sectors'),'best':v.get('best')} for v in result['followup'].get('joint',{}).get('signals',[])],'scope':result['smoke_metadata']}
(base/'smoke-summary.json').write_text(json.dumps(summary,indent=2,allow_nan=False));print(json.dumps(summary,indent=2),flush=True)
