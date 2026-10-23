#!/usr/bin/env python3
"""Offline CPU/GPU replay of retained science, with a full worker-pool speed gate.

No network, queue changes, or result uploads. Both engines receive identical
retained data. Cadence export, reference+expanded search, and full LEO flux vetting
run normally; acquisition, external catalog queries and server sync are excluded.
"""
import argparse
import contextlib
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest.mock import patch

for name in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS','VECLIB_MAXIMUM_THREADS'):
    os.environ[name]='1'
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'services/worker'))


def initialize(root, ready):
    os.environ['EXOPLANET_WORLD_WORK_ROOT']=root
    from app.discovery import bls,bls_metal
    from app.discovery.network import file_lock
    # Neither engine is charged for imports or one-time compilation in steady
    # throughput comparisons. The runtime still validates every warm process.
    assert bls.kernel() is not None
    with file_lock('bls-metal-device',timeout=180):
        assert bls_metal.kernel() is not None
    from app.discovery import science,search_cache,reports,cadence
    from app.discovery import leo_ses
    ready.put(os.getpid())


def replay(task):
    path,mode=task
    path=Path(path)
    os.environ['EXOPLANET_WORLD_DISCOVERY_BLS_BACKEND']=mode
    import numpy as np
    from app.discovery import science,search_cache,reports,cadence,bls_metal
    np.random.seed(7319)
    d=cadence.read_table(path)
    saved=json.loads(next(path.parent.glob('result-*.json')).read_text())
    curves=[]
    for sector in np.unique(d['sector']):
        m=d['sector']==sector;original=d['corrected_normalized'][m];detrended=d['detrended_normalized'][m]
        curves.append({'time':d['time_btjd'][m],'flux':original,'raw':d['raw_normalized'][m],
                       'error':d['flux_error'][m]*original/detrended,'sector':d['sector'][m],
                       'metadata':{'input_cadences':int(m.sum()),'retained_cadences':int(m.sum())}})
    options={**saved['options'],'reference_sectors':[int(curves[-1]['sector'][0])]}
    bls_metal.diagnostics(reset=True)
    with tempfile.TemporaryDirectory(prefix='bls-gpu-replay-') as folder, open(os.devnull,'w') as quiet:
        directory=Path(folder)
        with contextlib.redirect_stdout(quiet), patch.object(search_cache,'cached_enhanced_search',
                side_effect=lambda c,k,o,p,compute:compute(c,k,o,p)):
            begin=time.perf_counter();cpu=time.process_time()
            out=science.search(curves,saved['known'],options,lambda *_:None)
            search_seconds=time.perf_counter()-begin
            rows=out.pop('csv_data')
            out['cadence_evidence']=cadence.write_curve(directory,saved['tic'],out['columns'],rows)
            for lane,values in out.pop('lane_data',{}).items():
                out['analysis_lanes'][lane]['cadence_evidence']=cadence.write_table(
                    directory/f"curve-{saved['tic']}-{lane}.npz",values['columns'],values['rows'],{'analysis_lane':lane})
            out.update(tic=saved['tic'],star=saved.get('star',{}),known=saved['known'],options=options)
            vet_start=time.perf_counter();reports.build_reports(directory,out,render=False)
            vet_seconds=time.perf_counter()-vet_start
            elapsed=time.perf_counter()-begin;cpu=time.process_time()-cpu
        canonical=json.dumps(out,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
        return {'curve_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'cadences':len(d),
                'sectors':len(curves),'mode':mode,'wall_seconds':elapsed,'cpu_seconds':cpu,
                'search_seconds':search_seconds,'vetting_seconds':vet_seconds,
                'scientific_sha256':hashlib.sha256(canonical).hexdigest(),
                'candidates':len(out['candidates']),'gpu':bls_metal.diagnostics()}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('curves',type=Path,nargs='+')
    parser.add_argument('--workers',type=int,default=14)
    parser.add_argument('--repeats',type=int,default=3)
    parser.add_argument('--waves',type=int,default=2,help='Queued waves per worker, to include steady throughput')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--qualify-root',type=Path,help='Write an enable/disable decision into this helper work root')
    args=parser.parse_args()
    if not 1<=args.workers<=32 or args.repeats<2 or args.waves<1: parser.error('Use 1–32 workers, positive waves, and at least two paired repetitions')
    from app.discovery import bls_metal
    context=mp.get_context('spawn')
    ready=context.Queue()
    with tempfile.TemporaryDirectory(prefix='bls-gpu-pool-') as root:
        os.environ['EXOPLANET_WORLD_WORK_ROOT']=root
        with context.Pool(args.workers,initializer=initialize,initargs=(root,ready)) as pool:
            for _ in range(args.workers): ready.get(timeout=240)
            print('All workers warm',flush=True)
            curves=[str(p.resolve()) for p in args.curves]
            tasks=[curves[i%len(curves)] for i in range(max(args.workers*args.waves,len(curves)))]
            rounds=[];reference={};exact=True
            for repetition in range(args.repeats):
                for mode in (('cpu','metal') if repetition%2==0 else ('metal','cpu')):
                    start=time.perf_counter();rows=pool.map(replay,[(p,mode) for p in tasks],chunksize=1)
                    elapsed=time.perf_counter()-start
                    for row in rows:
                        key=row['curve_sha256'];digest=row['scientific_sha256']
                        if key in reference and reference[key]!=digest: exact=False
                        reference.setdefault(key,digest)
                    row={'repetition':repetition,'mode':mode,'wall_seconds':elapsed,
                         'jobs':len(tasks),'jobs_per_hour':len(tasks)*3600/elapsed,'results':rows}
                    rounds.append(row)
                    print(json.dumps({k:v for k,v in row.items() if k!='results'}),flush=True)
                    args.output.write_text(json.dumps({'exact_outputs':exact,'rounds':rounds},indent=2)+'\n')
            cpu=statistics.median(r['wall_seconds'] for r in rounds if r['mode']=='cpu')
            gpu=statistics.median(r['wall_seconds'] for r in rounds if r['mode']=='metal')
            # Require repeated wins and a margin above timing noise.
            wins=sum(next(r['wall_seconds'] for r in rounds if r['mode']=='metal' and r['repetition']==i)<
                     next(r['wall_seconds'] for r in rounds if r['mode']=='cpu' and r['repetition']==i)
                     for i in range(args.repeats))
            exercised=all(sum(row['gpu']['gpu_calls'] for row in r['results'])>0 for r in rounds if r['mode']=='metal')
            run=bls_metal.kernel()
            report={'schema':1,'identity':bls_metal.profile_identity(),'device':run.device,
                    'scope':'Offline reference+expanded search, lossless cadence storage, and LEO vetting. Live acquisition/catalog/sync excluded.',
                    'workers':args.workers,'waves':args.waves,'exact_outputs':exact,'gpu_exercised':exercised,
                    'cpu_median_seconds':cpu,'gpu_median_seconds':gpu,'pool_speedup':cpu/gpu,
                    'paired_wins':wins,'repeats':args.repeats,'enabled':exact and exercised and cpu/gpu>=1.05 and wins==args.repeats,
                    'rounds':rounds}
            args.output.write_text(json.dumps(report,indent=2)+'\n')
            if args.qualify_root:
                from app.discovery.archive import atomic_json
                os.environ['EXOPLANET_WORLD_WORK_ROOT']=str(args.qualify_root.resolve())
                atomic_json(bls_metal.profile_path(),{k:v for k,v in report.items() if k!='rounds'})
            print(json.dumps({k:v for k,v in report.items() if k!='rounds'},indent=2),flush=True)
            if not exact: raise SystemExit('Scientific outputs differ; GPU not enabled')


if __name__=='__main__': main()
