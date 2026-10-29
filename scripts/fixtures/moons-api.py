"""Isolated loopback-only Moons UI fixture; never use a production work root."""
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

import numpy as np
from fastapi import FastAPI,Header,HTTPException

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'services/worker'))
from app.moons.store import Store,identity
from app.moons.cache import Cache
from app.moons.manager import Manager
from app.moons.api import router
from app.moons.archive import normalised_key
from app.moons.engine import run,CAPABILITY,JOINT_CAPABILITY

location=Path(os.environ.get('MOONS_TEST_ROOT','runtime/moons-ui-fixture')).resolve()
if 'moons' not in location.name or location==ROOT:raise RuntimeError('Use an explicitly owned Moons fixture directory.')
store=Store(location);cache=Cache(store,budget_bytes=64*1024**2,free_bytes=0)
manager=Manager(store,cache,budget=int(os.environ.get('MOONS_TEST_BUDGET','180')),followup_budget=int(os.environ.get('MOONS_TEST_DEEP_BUDGET','360')))
spec=importlib.util.spec_from_file_location('moon_science_fixture',ROOT/'scripts/test-moons-inference.py')
fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
app=FastAPI(docs_url=None,redoc_url=None)
def authorize(authorization:str|None=Header(default=None)):
    if authorization!='Bearer moons-local-test':raise HTTPException(401,'Fixture authorization required.')
app.include_router(router(manager,authorize))

def seed(index):
    target={**copy.deepcopy(fixture.TARGET),'id':identity({'fixture':index}),'name':f'Synthetic validation {index} b',
        'host':f'Synthetic validation {index}','tic':str(123+index),'catalogue':{'provider':'SYNTHETIC LOCAL VALIDATION','checked_at':store.clock()},
        'parameter_sha256':identity(fixture.TARGET['parameters']),'assessment':{'state':'not-searched'}}
    product={'target_name':target['tic'],'sequence_number':1,'provenance_name':'SPOC','t_exptime':300,
        'obsid':index+1,'t_min':99,'t_max':266,'dataURL':f'mast:TESS/product/moons-fixture-{index}_lc.fits'}
    product['product_key']=identity({k:product.get(k) for k in ('dataURL','obsid','sequence_number','provenance_name','t_exptime')})
    target['coverage']={'state':'available','products':[product],'checked_at':store.clock()}
    curve=fixture.physical_fixture(moon=index==3,seed=36+index,events=12);curve['metadata']['product']=product
    output=io.BytesIO();np.savez_compressed(output,**{k:v for k,v in curve.items() if k!='metadata'},metadata=np.asarray(json.dumps(curve['metadata'])))
    reservation=cache.reserve(normalised_key(product),1024**2)
    if reservation['state']=='download':cache.install(reservation,[output.getvalue()])
    store.upsert_targets([target]);manager.reconcile(target['id'])
    return target['id']

for index in range(4):seed(index)
store.set_meta('catalogue',{'provider':'SYNTHETIC LOCAL VALIDATION','checked_at':store.clock(),'count':4})

@app.get('/__test/state')
def state():
    with store.connection() as db:
        leases=[dict(row) for row in db.execute('SELECT * FROM leases').fetchall()]
    return {**manager.summary(),'leases':leases,'targets':store.targets()['targets']}

@app.post('/__test/expire')
def expire():
    with store.connection(write=True) as db:db.execute('UPDATE leases SET expires=0')
    store.expire();return state()

@app.post('/__test/complete')
def complete():
    peer,instance=str(uuid4()),str(uuid4())
    store.register(peer,instance,sequence=0,capabilities=[CAPABILITY,JOINT_CAPABILITY],memory_bytes=1024**3,input_bytes=64*1024**2)
    for _ in range(100):
        task=manager.claim(peer,instance)
        if not task:break
        context={parent:store.result(parent) for parent in task['specification']['dependencies']}
        paths={identifier:cache.path(identifier) for identifier in task['specification']['inputs']}
        result=run(task['specification'],paths,context,checkpoint=task['checkpoint']['data'] if task['checkpoint'] else None)
        manager.publish(task['id'],peer,instance,task['attempt'],result)
    return state()
