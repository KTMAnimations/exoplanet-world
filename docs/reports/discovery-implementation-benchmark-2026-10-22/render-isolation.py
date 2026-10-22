from pathlib import Path
import os,sys,json,time,copy,hashlib,warnings
from unittest.mock import patch
os.environ.update(OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1',NUMEXPR_NUM_THREADS='1',MPLBACKEND='Agg',EXORELAY_WORK_ROOT='/tmp/exorelay-discovery-implementation-bench/render-isolation-work')
R=Path('/tmp/exorelay-discovery-implementation-bench')
SOURCE=R/'final-timing-source'
sys.path.insert(0,str(SOURCE/'services/worker'))
from app.discovery import science,reports
from app.discovery.cadence import write_table
from leo_vetter.main import TCELightCurve
import numpy as np
warnings.filterwarnings('ignore')
manifest=json.loads((R/'native3-stellar/manifest.json').read_text())
output=R/'render-isolation-complete'
output.mkdir(exist_ok=False)
rows=[]
for i,item in enumerate(manifest['inputs']):
 assert hashlib.sha256(Path(item['path']).read_bytes()).hexdigest()==item['sha256']
 curve=science.load_curve(Path(item['path']),item['product'],item['tic'])
 known={'signals':[],'checks':[{'source':'LOCAL BLIND TEST ONLY','status':'checked'}],'exofop_url':''}
 result=science.search([curve],known,manifest['search'],lambda *a:None)
 data=np.asarray(list(result.pop('csv_data')));lanes=result.pop('lane_data')
 result.update(tic=item['tic'],star=item['star'],known=known,products=[curve['metadata']])
 data=np.rec.fromarrays(data.T,names=result['columns'])
 record={'tic':item['tic'],'input_sha256':item['sha256'],'candidates':len(result['candidates']),'stages':{}}
 versions={}
 for stage in (('full','headless') if i%2==0 else ('headless','full')):
  directory=output/item['tic']/stage;directory.mkdir(parents=True)
  for lane,payload in lanes.items():write_table(directory/f'curve-{item["tic"]}-{lane}.npz',payload['columns'],payload['rows'])
  arm=copy.deepcopy(result)
  t,c=time.perf_counter(),time.process_time()
  reports.build_reports(directory,arm,render=stage=='full',data=data)
  record['stages'][stage]={'wall_seconds':time.perf_counter()-t,'cpu_seconds':time.process_time()-c}
  versions[stage]=arm
 assert [c['vetting'] for c in versions['full']['candidates']]==[c['vetting'] for c in versions['headless']['candidates']]
 record['full_headless_vetting_identical']=True
 before=copy.deepcopy([c['vetting'] for c in versions['headless']['candidates']])
 t,c=time.perf_counter(),time.process_time()
 with patch.object(TCELightCurve,'compute_flux_metrics',side_effect=AssertionError('Rendering reran numerical fit')) as compute:
  reports.build_reports(output/item['tic']/'headless',versions['headless'],render=True,vet=False,data=data)
  assert compute.call_count==0
 record['stages']['saved_metric_render']={'wall_seconds':time.perf_counter()-t,'cpu_seconds':time.process_time()-c}
 assert before==[c['vetting'] for c in versions['headless']['candidates']]
 record['saved_metric_render_vetting_identical']=True
 record['rendered_figures']=len(versions['headless'].get('figures',[]))+sum(len(c.get('figures',[])) for c in versions['headless']['candidates'])
 record['figure_errors']=[c.get('figure_error') for c in versions['headless']['candidates'] if c.get('figure_error')]
 rows.append(record)
 print(item['tic'],record,flush=True)
report={'scope':'Same guarded engine on three named regression hosts. Search performed once, copied results used for full and headless numerical reports. Saved-metric render forbids recomputing LEO flux metrics. Per-host order alternates; whole-run wall is contended by the separate accuracy experiment. CPU time is measured in this process.','source_sha256':{str(p.relative_to(SOURCE)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((SOURCE/'services/worker/app/discovery').glob('*.py'))},'manifest_sha256':hashlib.sha256((R/'native3-stellar/manifest.json').read_bytes()).hexdigest(),'scorer_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),'cases':rows,'cpu_seconds':{s:sum(r['stages'][s]['cpu_seconds'] for r in rows) for s in ('full','headless','saved_metric_render')}}
(output/'report.json').write_text(json.dumps(report,indent=2)+'\n')
