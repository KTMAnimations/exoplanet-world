#!/usr/bin/env python3
"""Bounded feasibility comparison of the published nuance implementation.

Search-only endpoint on pinned real photons: no source/FPP qualification. An
unfinished search is a resource failure, not a successful detection experiment.
Requires an isolated optional environment; production dependencies do not change.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

os.environ.update(OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', JAX_NUM_THREADS='1',
                  XLA_FLAGS='--xla_cpu_multi_thread_eigen=false --xla_force_host_platform_device_count=1')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'services/worker'))


def scientific_hashes():
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted((ROOT/'services/worker/app/discovery').rglob('*'))
            if p.is_file() and p.suffix in {'.py', '.json'}}


def child(args):
    import numpy as np
    from app.discovery import science
    from app.discovery.archive import recent_products
    manifest = json.loads(args.manifest.read_text())
    selected = [i for i in manifest['inputs'] if (i['tic'] == args.tic if args.tic else i['pipeline'] == 'SPOC' and i['partition'] == 'development')
                and i['star'].get('mass') and i['star'].get('radius', 100) < 10]
    item = sorted(selected, key=lambda i:i['tic'])[0]
    original = recent_products([p['product'] for p in item['products']], 1)[0]
    product = next(p for p in item['products'] if p['product']['dataURL'] == original['dataURL'])
    b = Path(product['path']).read_bytes()
    if hashlib.sha256(b).hexdigest() != product['sha256']:
        raise ValueError('Frozen input bytes changed')
    curve = science.load_curve(Path(product['path']), original, item['tic'])
    keep = curve['time'] < curve['time'].min() + 8
    original_t = curve['time'][keep]; flux = curve['flux'][keep].copy(); errors = curve['error'][keep]
    truth = []
    if args.kind.startswith('injection') or args.kind == 'multi':
        import batman
        import math
        index = 0 if args.kind == 'injection0' else 1
        rng = np.random.default_rng(int(hashlib.sha256((item['tic']+args.kind+'joint-noise-v1').encode()).hexdigest()[:16],16))
        specifications = [(float(np.exp(rng.uniform(np.log(.7),np.log(4.)))), [300.,1000.][index])]
        if args.kind == 'multi':
            specifications = [(1.2345,3000.),(2.8713,500.)]
        for period,depth in specifications:
            radius=math.sqrt(depth/1e6);b=.3;star=item['star']
            axis=(2942.2062175044193*star['mass']*period**2/(4*math.pi**2))**(1/3)/star['radius']
            epoch=float(original_t.min()+rng.uniform(0,period))
            duration=period/math.pi*math.asin(math.sqrt(((1+radius)**2-b*b)/(axis*axis-b*b)))
            params=batman.TransitParams();params.per,params.t0,params.rp,params.a=period,epoch,radius,axis
            params.inc,params.ecc,params.w=math.degrees(math.acos(b/axis)),0.,90.;params.u,params.limb_dark=[.3,.2],'quadratic'
            model=batman.TransitModel(params,original_t,supersample_factor=7,exp_time=float(np.median(np.diff(original_t)))).light_curve(params)
            flux*=model
            cycles,counts=np.unique(np.rint((original_t[abs(science.phase(original_t,period,epoch))<duration/2]-epoch)/period).astype(int),return_counts=True)
            truth.append({'period':period,'epoch':epoch,'duration':duration,'depth_ppm':depth,
                          'eligible':int(sum(counts>=2))>=2})
    elif args.kind == 'inverted':
        flux = 2-flux
    elif args.kind == 'block-permuted':
        rng=np.random.default_rng(int(item['tic']));groups=np.array_split(np.arange(len(flux)),16)
        order=np.concatenate([groups[i] for i in rng.permutation(len(groups))]);flux,errors=flux[order],errors[order]
    t, f, e = science.bin_series(original_t, flux, errors)
    for planet in truth:
        planet['epoch'] -= float(t.min())
    t = t-t.min(); f = f-1
    durations = np.array([.5, 1., 2., 3., 4.5, 6.])/24
    # Same period grid and duration bank in both arms; do not compare a coarse
    # fast approximation to the full reference grid without saying so.
    bands = science.search_grid(.5, 4., float(np.ptp(t)), float(np.median(np.diff(t))))
    periods = np.unique(np.concatenate([b['periods'] for b in bands]))
    started = time.monotonic()
    print(json.dumps({'stage':'loaded','tic':item['tic'],'cadences':len(t),'periods':len(periods),
                      'input_sha256':product['sha256'],'engine':args.engine}),flush=True)
    answers=[]
    if args.engine == 'bls':
        trend = science.detrend(t, f+1, np.zeros(len(t)),2.)
        mask=np.zeros(len(t),dtype=bool)
        for _ in range(2):
            search = science.BoxLeastSquares(t[~mask],((f+1)/trend)[~mask],(e/trend)[~mask])
            result = search.power(periods,durations,objective='snr',oversample=10);best=int(np.argmax(result.power))
            answer = {'period_days':float(result.period[best]),'epoch_relative_days':float(result.transit_time[best]),
                      'duration_days':float(result.duration[best]),'search_statistic':float(result.power[best])}
            answers.append(answer)
            mask |= abs(science.phase(t,answer['period_days'],answer['epoch_relative_days']))<answer['duration_days']*.8
            trend=science.detrend(t,f+1,np.zeros(len(t)),2.,mask)
    else:
        import jax
        import jax.numpy as jnp
        import tinygp
        from scipy.optimize import minimize
        from nuance import linear_search, periodic_search, core
        from unittest.mock import patch
        from multiprocess.dummy import Pool
        from tinygp import kernels
        def make(theta):
            amplitude, scale, jitter = jnp.exp(theta)
            return tinygp.GaussianProcess(kernels.quasisep.Exp(scale, amplitude), t, diag=e**2+jitter**2, mean=0.)
        loss=jax.jit(jax.value_and_grad(lambda theta:-make(theta).log_probability(f)))
        scatter=max(float(np.std(f)),float(np.median(e)))
        fit=minimize(loss,np.log([scatter,1.,np.median(e)*.1]),jac=True,method='L-BFGS-B',
                     bounds=np.log([[scatter*.001,scatter*10],[.5,20],[np.median(e)*.001,scatter]]),options={'maxiter':100})
        gp=make(fit.x)
        print(json.dumps({'stage':'noise_fit','success':bool(fit.success),'seconds':time.monotonic()-started}),flush=True)
        if not fit.success:
            raise ValueError('Noise optimization did not converge; do not score a failed fit.')
        X=np.ones((1,len(t)))
        for _ in range(2):
            ls=linear_search(t,f,gp=gp,X=X,progress=False)(t,durations)
            snr_function=jax.jit(core.snr(t,f,gp=gp,X=X))
            # Bound CPU use while retaining the published likelihood/folding.
            with patch('multiprocess.Pool',lambda:Pool(1)):
                snr, params=periodic_search(t,durations,ls,snr_function,progress=False)(periods)
            best=int(np.nanargmax(snr));epoch,duration,period=params[best]
            answers.append({'period_days':float(period),'epoch_relative_days':float(epoch),'duration_days':float(duration),
                            'search_statistic':float(snr[best])})
            X=np.vstack([X,(abs(science.phase(t,period,epoch))<duration/2).astype(float)])
    for planet in truth:
        planet['detected']=any(abs(c['period_days']/planet['period']-1)<=.001 and
            abs(science.phase(c['epoch_relative_days'],planet['period'],planet['epoch']))<=planet['duration'] for c in answers)
        planet['snr7_detected']=any(abs(c['period_days']/planet['period']-1)<=.001 and
            abs(science.phase(c['epoch_relative_days'],planet['period'],planet['epoch']))<=planet['duration'] and c['search_statistic']>=7 for c in answers)
    print(json.dumps({'stage':'complete','engine':args.engine,'tic':item['tic'],'kind':args.kind,
                      'wall_seconds':time.monotonic()-started,'candidates':answers,'truth':truth,
                      'snr7_triggers':sum(c['search_statistic']>=7 for c in answers)}),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--manifest',type=Path,required=True);p.add_argument('--output',type=Path)
    p.add_argument('--engine',choices=['bls','nuance']);p.add_argument('--timeout',type=int,default=240)
    p.add_argument('--tic');p.add_argument('--kind',default='native',choices=['native','inverted','block-permuted','injection0','injection1','multi'])
    p.add_argument('--partition',choices=['development','test']);p.add_argument('--workers',type=int,choices=[1,2],default=2)
    args=p.parse_args()
    if args.output is None:
        p.error('--output is required for an isolated comparison or child run')
    work = str((args.output/'work').resolve())
    os.environ.update(EXOPLANET_WORLD_WORK_ROOT=work, EXORELAY_WORK_ROOT=work)
    if args.engine:
        child(args);return
    if args.output.exists():raise ValueError('Use a new immutable comparison output directory.')
    args.output.mkdir(parents=True);records=[]
    if args.partition:
        items=json.loads(args.manifest.read_text())['inputs']
        targets=[i['tic'] for i in items if i['partition']==args.partition and i['star'].get('mass') and .05<i['star'].get('radius',100)<10]
        cases=[(engine,tic,kind) for tic in targets for kind in ('native','inverted','block-permuted','injection0','injection1','multi') for engine in ('bls','nuance')]
    else:
        cases=[(engine,args.tic,args.kind) for engine in ('bls','nuance')]
    frozen_script=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    provenance={'manifest_sha256':hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
                'script_sha256':frozen_script, 'source_sha256':scientific_hashes(),
                'versions':{name:importlib.metadata.version(name) for name in
                            ('nuance','jax','tinygp','numpy','scipy','astropy','batman-package')}}
    (args.output/'plan.json').write_text(json.dumps(provenance,indent=2))
    def execute(case):
        engine,tic,kind=case
        started=time.monotonic()
        command=[sys.executable,__file__,'--manifest',str(args.manifest),'--output',str(args.output),'--engine',engine,'--kind',kind]
        if tic:command+=['--tic',tic]
        try:
            r=subprocess.run(command,capture_output=True,text=True,timeout=args.timeout)
            record={'engine':engine,'state':'complete' if r.returncode==0 else 'failed',
                    'returncode':r.returncode,'stdout':r.stdout,'stderr':r.stderr}
        except subprocess.TimeoutExpired as exc:
            record={'engine':engine,'state':'timeout','stdout':(exc.stdout or b'').decode(errors='replace'),
                    'stderr':(exc.stderr or b'').decode(errors='replace')}
        record.update(elapsed_seconds=time.monotonic()-started,tic=tic,kind=kind)
        (args.output/f'{tic or "pilot"}-{kind}-{engine}.json').write_text(json.dumps(record,indent=2))
        print(engine,record['state'],round(record['elapsed_seconds'],1),flush=True)
        return record
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for future in as_completed([pool.submit(execute,c) for c in cases]):records.append(future.result())
    if hashlib.sha256(Path(__file__).read_bytes()).hexdigest()!=frozen_script:raise ValueError('Code changed during comparison')
    if scientific_hashes()!=provenance['source_sha256']:raise ValueError('Scientific source changed during comparison')
    (args.output/'comparison.json').write_text(json.dumps({**provenance,'records':records,
        'interpretation':'Feasibility and runtime only. No injection completeness, astrophysical false-positive rate, or source validation inferred.'},indent=2))


if __name__=='__main__':
    main()
