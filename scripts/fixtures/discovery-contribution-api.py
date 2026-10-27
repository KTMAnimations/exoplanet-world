"""Owned local integration fixture. Never imports the production app or stores."""
import os,json,time,hashlib,shutil
from pathlib import Path
from threading import RLock,Event
from uuid import uuid4
import numpy as np
from fastapi import FastAPI,Header,HTTPException
from app.discovery import archive,contribution,ledger,survey
from app.discovery.archive import atomic_json
from app.discovery.contribution_api import router
from app.discovery.contribution_science import checksum

# Refuse ordinary application/production runtime paths.
fixture_root = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "")).resolve()
if not any(p.name.startswith(("exoplanet-discovery-fixture-", "exoplanet-discovery-benchmark-")) and p.parent == Path("/tmp").resolve() for p in (fixture_root, *fixture_root.parents)):
 raise RuntimeError("Use an isolated /tmp/exoplanet-discovery-fixture-* runtime for this test server.")

class Manager:
 def __init__(self):self.lock,self.stopping=RLock(),Event()
 def directory(self,owner,job):
  path=archive.root()/'shared/jobs'/str(job);path.mkdir(parents=True,exist_ok=True);return path
 def read(self,owner,job):return json.loads((self.directory(owner,job)/'job.json').read_text())
manager=Manager();switch={'enabled':True}
survey.enabled=lambda:switch['enabled']

def authorize(authorization: str|None=Header(default=None)):
 if authorization!='Bearer discovery-fixture-token':raise HTTPException(401)
app=FastAPI();app.include_router(router(manager,authorize))

@app.get('/__test/state')
def state():
 return {'jobs':[json.loads(p.read_text()) for p in (archive.root()/'shared/jobs').glob('*/job.json')],
         'peers':[json.loads(p.read_text()) for p in (archive.root()/'contributors').glob('*.json')]}

@app.post('/__test/expire')
def expire():
 with manager.lock:
  for p in (archive.root()/'shared/jobs').glob('*/job.json'):
   job=json.loads(p.read_text())
   if job.get('remote_execution'):
    job['remote_execution']['expires_at']=time.time()-1;atomic_json(p,job)
  # Production's supervisor runs this every five seconds. The isolated fixture
  # has no supervisor, so execute the identical recovery step explicitly.
  from app.discovery.remote import maintain
  maintain(manager)
 return {'expired':True}

@app.post('/__test/pause/{paused}')
def pause(paused:bool):switch['enabled']=not paused;return switch

def add_jobs(count=6):
 existing=len(list((archive.root()/"shared/jobs").glob("*/job.json")))
 for number in range(existing,existing+count):
  identifier=str(uuid4());directory=manager.directory(None,identifier)
  t=np.arange(0,6,5/1440)+1600; rng=np.random.default_rng(113+number)
  f=1+rng.normal(0,.0005,len(t));f[abs((t-1600.2+.823/2)%.823-.823/2)<.035]-=.004
  details={'input_cadences':len(t),'retained_cadences':len(t),'sector':12,'pipeline':'SYNTHETIC LOCAL TEST'}
  metadata={'schema':1,'target':str(12300+number),'options':dict(period_min=.5,period_max=2.,trend_days=2.,mask_known=False,reference_sectors=[12]),
            'known':{'signals':[],'checks':[]},'star':{},'curves':[details],'products':[],'coverage':{}}
  arrays={'metadata':np.asarray(json.dumps(metadata)),**{'0_'+k:v for k,v in dict(time=t,flux=f,raw=f.copy(),error=np.full(len(t),.0005),sector=np.full(len(t),12)).items()}}
  np.savez_compressed(directory/'browser-inputs.npz',**arrays)
  job=dict(id=identifier,owner=ledger.SHARED_OWNER,shared=True,survey=True,operation='search',state='queued',targets=[metadata['target']],sectors=[12],source='auto',period_min=.5,period_max=2.,trend_days=2.,mask_known=False,created_at=time.time(),request_key=str(uuid4()),browser_inputs=dict(sha256=checksum(directory/'browser-inputs.npz'),bytes=(directory/'browser-inputs.npz').stat().st_size))
  atomic_json(directory/'job.json',job)


@app.post("/__test/add")
def add():
 add_jobs()
 return {"added":6}

@app.post('/__test/recovery')
def recovery_job():
 # Isolate lease recovery from assignments left by earlier browser scenarios.
 with manager.lock:
  for path in (archive.root()/'shared/jobs').glob('*/job.json'):
   job=json.loads(path.read_text());job.pop('remote_execution',None);job.update(state='complete')
   atomic_json(path,job);ledger.release(job['id'])
  add_jobs(1)
 return {'ready':True}

@app.post('/__test/real')
def real():
 """Load only the operator-selected public parity inputs into this fixture."""
 manifest=Path(os.environ.get('DISCOVERY_FIXTURE_REAL_CASES','')).resolve()
 if not manifest.is_file() or not any(p.name.startswith('exoplanet-discovery-benchmark-') and p.parent==Path('/tmp').resolve() for p in manifest.parents):
  raise HTTPException(409,'Configure an owned public parity manifest for this fixture.')
 with manager.lock:
  for path in (archive.root()/'shared/jobs').glob('*/job.json'):
   job=json.loads(path.read_text());job.pop('remote_execution',None);job.update(state='complete')
   atomic_json(path,job);ledger.release(job['id'])
  identifiers=[]
  for case in json.loads(manifest.read_text()):
   if case['state']!='prepared':raise HTTPException(409,'A selected public case is unavailable.')
   source=Path(case['input'])
   if checksum(source)!=case['input_sha256']:raise HTTPException(409,'Pinned public input changed.')
   with np.load(source,allow_pickle=False) as saved:metadata=json.loads(str(saved['metadata'].item()))
   identifier=str(uuid4());identifiers.append(identifier);directory=manager.directory(None,identifier)
   shutil.copyfile(source,directory/'browser-inputs.npz')
   job=dict(id=identifier,owner=ledger.SHARED_OWNER,shared=True,survey=True,operation='search',state='queued',
       targets=[metadata['target']],sectors=metadata['options']['reference_sectors'],source='auto',
       period_min=.5,period_max=15.,trend_days=2.,mask_known=False,created_at=time.time(),request_key=str(uuid4()),
       browser_inputs=dict(sha256=checksum(source),bytes=source.stat().st_size),parity_case=case['tic'])
   atomic_json(directory/'job.json',job)
 return {'jobs':identifiers}

add_jobs()
