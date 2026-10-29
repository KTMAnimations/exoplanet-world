"""Opt-in real TESS validation through HTTP and two native contributor pools.

Uses a previously ingested catalogue only to select the named real planet, then
refreshes its public sector coverage and downloads inputs on demand. This writes
only an explicit validation directory and never publishes to the production site.
"""
from contextlib import contextmanager
import argparse
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services'), str(ROOT / 'services/worker')]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--target', default='WASP-18 b')
    parser.add_argument('--catalogue', type=Path, default=ROOT/'runtime/moons-validation/archive')
    parser.add_argument('--root', type=Path, default=ROOT/'runtime/moons-validation/real-compute')
    parser.add_argument('--budget', type=int, default=512)
    parser.add_argument('--deadline', type=int, default=1200)
    parser.add_argument('--controls', action='store_true')
    parser.add_argument('--mission',choices=['all','TESS','Kepler'],default='all')
    parser.add_argument('--max-campaigns',type=int,help='Explicit validation-only subset; production retains all campaigns.')
    args = parser.parse_args()
    location = args.root.resolve()
    if not location.is_relative_to(ROOT/'runtime/moons-validation'):
        raise ValueError('Use the dedicated runtime/moons-validation directory.')
    location.mkdir(parents=True, exist_ok=True)
    os.environ['EXOPLANET_WORLD_WORK_ROOT'] = str(location/'network')
    from fastapi import FastAPI, Header, HTTPException
    import uvicorn
    from app.moons.store import Store
    from app.moons.cache import Cache
    from app.moons.manager import Manager
    from app.moons.api import router
    from app.moons import archive,kepler
    from local_runner.moons import MoonsPool
    from local_runner.discovery_resources import process_rss_bytes
    spec = importlib.util.spec_from_file_location('native_fixture', ROOT/'scripts/test-moons-native.py')
    fixture = importlib.util.module_from_spec(spec); spec.loader.exec_module(fixture)

    source = Store(args.catalogue)
    target = next(item for item in source.targets(search=args.target)['targets'] if item['name']==args.target)
    if args.mission!='TESS' and not target.get('kepid'):
        mapping,_=kepler.names(archive.CATALOG_URL)
        target['kepid']=mapping.get(target['name'])
    store = Store(location/'coordinator')
    cache = Cache(store, budget_bytes=64*1024**2, free_bytes=1024**3)
    manager = Manager(store, cache, budget=args.budget, followup_budget=args.budget*2)
    store.upsert_targets([target])
    products=[]
    if args.mission!='Kepler':products.extend(archive.coverage(store,target['tic'],force=True).get('products',[]))
    if args.mission!='TESS' and target.get('kepid'):products.extend(kepler.coverage(store,target['kepid'],force=True).get('products',[]))
    available=len(products)
    if args.max_campaigns:products=products[:args.max_campaigns]
    coverage={'state':'available' if products else 'unavailable','products':products}
    assert coverage['state']=='available' and coverage['products'], coverage
    store.patch_target(target['id'], coverage=coverage)
    manager.reconcile(target['id'])

    app = FastAPI()
    def authorize(authorization: str|None=Header(default=None)):
        if authorization != 'Bearer moons-local-test': raise HTTPException(401)
    app.include_router(router(manager, authorize))
    with socket.socket() as port:
        port.bind(('127.0.0.1',0)); selected_port=port.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=selected_port,log_level='warning'))
    thread=threading.Thread(target=server.run,daemon=True);thread.start()
    while not server.started: time.sleep(.05)

    class Cloud(fixture.FixtureCloud):
        transferred_bytes=0
        @contextmanager
        def stream(self,path,**options):
            with super().stream(path,**options) as response:
                self.transferred_bytes += int(response.headers.get('content-length','0'))
                yield response

    pools=[];clouds=[];max_rss=0;max_cache=0;started=time.monotonic();last=0
    completed=False
    try:
        for index in range(2):
            directory=location/f'contributor-{index}'
            cloud=Cloud(directory/'private',f'http://127.0.0.1:{selected_port}');clouds.append(cloud)
            pool=MoonsPool(cloud,directory);pools.append(pool)
            pool.configure(enabled=True,workers=1,memory_mib=2048);pool.start()
        while time.monotonic()-started < args.deadline:
            summary=manager.summary()
            maximum=summary['storage']['stored_bytes']+summary['storage']['reserved_bytes']
            max_cache=max(max_cache,maximum)
            assert maximum<=summary['storage']['limit_bytes'],summary
            tasks=store.target_tasks(target['id'])
            science=[task for task in tasks if task['stage'] in ('measure','diagnostics','joint','independent')]
            complete=bool(any(task['stage']=='independent' for task in science) and all(task['state']=='complete' for task in science))
            if complete and (not args.controls or all(task['state']=='complete' for task in tasks)):
                completed=True;break
            for pool in pools:
                with pool.lock: active=list(pool.tasks.values())
                for task in active:
                    if task.process and task.process.poll() is None:
                        max_rss=max(max_rss,process_rss_bytes(task.process.pid) or 0)
            if time.monotonic()-last>=10:
                print(json.dumps({'elapsed_seconds':round(time.monotonic()-started,1),'tasks':summary['tasks'],
                    'cache_mib':round(maximum/1024**2,2),'runner_messages':[pool.message for pool in pools],
                    'runner_errors':[pool.error for pool in pools]}),flush=True)
                last=time.monotonic()
            time.sleep(.5)
    finally:
        for pool in pools:
            pool.configure(enabled=False);pool.stop()
        report={'target':args.target,'completed_requested_scope':completed,'available_campaigns':available,
            'tested_campaigns':len(coverage['products']),'mission':args.mission,'validation_subset':bool(args.max_campaigns),
            'scope':('Explicit campaign subset' if args.max_campaigns else 'All available campaigns')+', bounded orbital fits, '+('all initially scheduled controls.' if args.controls else 'independent fit; controls may remain pending.'),
            'budget':args.budget,'elapsed_seconds':time.monotonic()-started,'peak_observed_child_rss_bytes':max_rss,
            'peak_coordinator_cache_plus_reservations':max_cache,'network_input_bytes_sent':sum(cloud.transferred_bytes for cloud in clouds),
            'science':manager.science,'summary':manager.summary(),'detail':manager.detail(target['id']),
            'native_cache':[pool.cache.summary() for pool in pools],
            'interpretation':'Engineering and scientific validation on real public data, not a moon discovery or an exhaustive search.'}
        (location/'report.json').write_text(json.dumps(report,indent=2))
        for cloud in clouds: cloud.close()
        server.should_exit=True;thread.join(timeout=10)
        print(json.dumps({key:value for key,value in report.items() if key not in ('detail','summary')}),flush=True)
    if not completed: raise RuntimeError('Validation reached its deadline; saved work remains in the validation directory.')


if __name__=='__main__': main()
