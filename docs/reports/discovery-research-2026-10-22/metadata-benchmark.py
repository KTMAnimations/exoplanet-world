import json,os,sys,time,tempfile,statistics
from pathlib import Path
sys.path.insert(0,str(Path(sys.argv[1])/'services/worker'))
base=Path(tempfile.mkdtemp(prefix='exorelay-discovery-metadata-'))
os.environ['EXORELAY_WORK_ROOT']=str(base)
from app.discovery import survey,archive,limits
from app.discovery.manager import DiscoveryManager,SHARED_OWNER
manager=DiscoveryManager(); manager._legacy_reused=True
shared=base/'discovery'/'shared'; jobs=shared/'jobs'; entries=shared/'entries'
entries.mkdir(parents=True)
actor='00000000-0000-4000-8000-000000000002'
def forbidden(*args,**kwargs): raise AssertionError('Network unexpectedly invoked')
archive.request_bytes=forbidden
results=[]
for count in (100,1000,5000,10000):
  for i in range(len(list(entries.glob('*.json'))),count):
    jid=f'00000000-0000-4000-8000-{i+10:012d}'
    folder=jobs/jid;folder.mkdir(parents=True)
    tic=str(i+1000000)
    (folder/'job.json').write_text(json.dumps({'id':jid,'owner':SHARED_OWNER,'shared':True,'survey':True,'state':'complete','created_at':i+1,'targets':[tic],'sectors':[1],'saved':{},'operation':'search'}))
    (folder/f'result-{tic}.json').write_text(json.dumps({'candidates':[],'known':{'checks':[]},'vetting_version':2,'created_at':time.time()}))
    entry={'tic':tic,'sector':1,'job_id':jid,'state':'complete','signals':[{'tic':tic,'rank':1,'status':'concern','catalog_status':'checked','followup_eligible':False,'flux_status':'concern','catalog_class':'unmatched'}],'completed_at':i+1,'errors':{}}
    (entries/f'{survey.entry_key(tic,1)}.json').write_text(json.dumps(entry))
  def setup_pending():
    archive.atomic_json(shared/'survey.json',{'state':'running','enabled':True,'pending':[{'tic':str(i+1000000),'sector':1} for i in range(50)],'page':1,'screened':count,'cycle':1})
  setup_pending()
  funcs={'ui_status':lambda:survey.status(actor),'manager_list':lambda:manager.list(SHARED_OWNER),'all_jobs':manager.all_jobs,'evidence_bytes':limits.evidence_bytes,'advance_duplicate':lambda:survey.advance(manager)}
  row={'jobs':count,'files':sum(1 for p in base.rglob('*') if p.is_file())}
  for name,fn in funcs.items():
    fn()
    samples=[]
    for _ in range(3):
      start=time.perf_counter();fn();samples.append(time.perf_counter()-start)
    row[name+'_median_seconds']=statistics.median(samples)
  setup_pending();before=len(survey.read(SHARED_OWNER)['pending']);survey.advance(manager);after=len(survey.read(SHARED_OWNER)['pending'])
  row['duplicate_entries_removed_per_advance']=before-after
  print(json.dumps(row),flush=True);results.append(row)
Path(sys.argv[2]).write_text(json.dumps({'python':sys.version,'platform':sys.platform,'scope':'Synthetic minimal ledger, warm OS caches, no network/no real light curves; concurrent science profiling may affect timings','data_root':str(base),'results':results},indent=2))
