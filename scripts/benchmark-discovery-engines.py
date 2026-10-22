#!/usr/bin/env python3
"""Offline first-peak CPU/GPU bake-off on identical frozen real FITS inputs.

This is an experimental kernel harness, not a production engine switch. Scores,
templates and searched durations differ; compare recovery, not score magnitudes.
CUDA engines are reported unavailable when hardware/dependencies are missing.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

ENGINES = ('bls', 'tls-exact', 'tls-approximate', 'cuvarbase', 'cetra')
REFERENCES = {
    'bls': 'https://docs.astropy.org/en/stable/timeseries/bls.html',
    'tls': 'https://transitleastsquares.readthedocs.io/en/latest/',
    'cuvarbase': 'https://cuvarbase.readthedocs.io/en/latest/bls.html',
    'cetra': 'https://github.com/leigh2/cetra/tree/93aa3953a69f690ba9cc0926bafe9c86e37c4280',
}


def digest(content):
    return hashlib.sha256(content).hexdigest()


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def evaluate(engine, tx, fy, er, periods, durations, df, bounds):
    import numpy as np
    from astropy.timeseries import BoxLeastSquares
    pmin, pmax = bounds
    model = BoxLeastSquares(tx, fy, er)
    if engine == 'bls':
        best = None
        for offset in range(0, len(periods), 4096):
            section = model.power(periods[offset:offset + 4096], durations, objective='snr', oversample=10)
            index = int(np.argmax(section.power))
            if best is None or section.power[index] > best[0]:
                best = (float(section.power[index]), float(section.period[index]))
        period = best[1]
        specification = {'trials': len(periods), 'statistic': 'Astropy BLS depth SNR'}
    elif engine.startswith('tls-'):
        from transitleastsquares import transitleastsquares
        found = transitleastsquares(tx, fy, er, verbose=False).power(
            period_min=pmin, period_max=pmax, n_transits_min=2, use_threads=1,
            show_progress_bar=False, verbose=False,
            backend='fused' if engine == 'tls-exact' else 'fused-pl')
        return {'period_days': float(found.period), 'epoch_btjd': float(found.T0),
                'duration_hours': float(found.duration) * 24, 'score': float(found.SDE),
                'trials': len(found.periods), 'statistic': 'TLS SDE',
                'policy': 'TLS 2 default stellar priors, duration/templates and optimal grid; approximate fused-pl explicitly separated'}
    elif engine == 'cuvarbase':
        from cuvarbase.bls import eebls_gpu_fast
        import pycuda.driver as cuda
        # GPU internally uses float32: translate time origin before casting.
        frequencies = (1 / periods)[::-1]
        powers = eebls_gpu_fast(tx - tx.min(), fy, er, frequencies,
            qmin=durations.min() * frequencies, qmax=durations.max() * frequencies,
            ignore_negative_delta_sols=True, freq_batch_size=256)
        cuda.Context.synchronize()
        period = float(1 / frequencies[int(np.argmax(powers))])
        specification = {'trials': len(frequencies), 'gpu': cuda.Context.get_device().name(),
            'statistic': 'GPU BLS coarse power followed by Astropy local refinement',
            'policy': 'Same coarse frequency grid; continuous q-family and GPU float32 differ from Astropy duration templates'}
    else:
        from cetra import LightCurve, TransitDetector
        import pycuda.driver as cuda
        detector = TransitDetector(LightCurve(tx - tx.min(), fy, er), durations=durations, verbose=False)
        detector.linear_search()
        detector.period_search(periods=np.sort(periods), min_period=pmin, max_period=pmax,
            n_transits_min=2, random_order=False, verbose=False)
        found = detector.get_max_likelihood_periodic_transit()
        cuda.Context.synchronize()
        return {'period_days': float(found.period), 'epoch_btjd': float(found.t0 + tx.min()),
                'duration_hours': float(found.duration) * 24, 'score': float(found.depth / found.depth_error),
                'trials': len(periods), 'gpu': cuda.Context.get_device().name(), 'statistic': 'CETRA default physical template SNR',
                'policy': 'Same supplied period/duration grids; CETRA resampling, physical model and astrophysical duration bounds differ'}
    local = 1 / np.linspace(max(1 / pmax, 1 / period - 2 * df), min(1 / pmin, 1 / period + 2 * df), 1001)
    found = model.power(local, durations, objective='snr', oversample=20)
    index = int(np.argmax(found.power))
    return {**specification, 'period_days': float(found.period[index]), 'epoch_btjd': float(found.transit_time[index]),
            'duration_hours': float(found.duration[index]) * 24, 'score': float(found.power[index]), 'refinement_trials': 1001}


def child(args):
    started = time.perf_counter()
    sys.path.insert(0, str(args.source / 'services/worker'))
    output = {'engine': args.child, 'state': 'running', 'records': [], 'references': REFERENCES,
              'platform': platform.platform(), 'python': sys.version, 'logical_cpus': os.cpu_count(),
              'manifest_sha256': digest(args.manifest.read_bytes()),
              'source_hashes': {p.name: digest(p.read_bytes()) for p in sorted((args.source / 'services/worker/app/discovery').glob('*.py'))},
              'scope': 'First peak only after identical pinned preprocessing; excludes vetting, source analysis, archive I/O and multi-planet recovery',
              'limitations': ['No threshold calibration across different statistics', 'Timing on a busy host is not isolated throughput',
                              'No recovery conclusion without injected/reference truth; native inputs have unknown labels']}
    destination = args.output / (args.child + '.json')
    try:
        import numpy as np
        from app.discovery.science import load_curve, detrend, search_cadences, bin_series
        packages = ('numpy', 'astropy', 'lightkurve', 'transitleastsquares', 'cuvarbase', 'cetra', 'pycuda')
        output['versions'] = {}
        for package in packages:
            try:
                output['versions'][package] = importlib.metadata.version(package)
            except importlib.metadata.PackageNotFoundError:
                pass
        dependency = {'tls-exact':'transitleastsquares', 'tls-approximate':'transitleastsquares', 'cuvarbase':'cuvarbase', 'cetra':'cetra'}.get(args.child)
        if dependency and dependency not in output['versions']:
            raise ImportError('Optional engine is not installed: ' + dependency)
        if args.child.startswith('tls-') and output['versions']['transitleastsquares'] != '2.0.1':
            raise ImportError('This adapter requires transitleastsquares==2.0.1')
        output['import_wall_seconds'] = time.perf_counter() - started
        manifest = json.loads(args.manifest.read_text())
        inputs = [i for i in sorted(manifest['inputs'], key=lambda i:i['id']) if i.get('partition') == args.partition and i.get('state') == 'ready'][:args.limit]
        for item in inputs:
            path = Path(item['path'])
            if digest(path.read_bytes()) != item['sha256']:
                raise ValueError('Input hash mismatch: ' + item['id'])
            preparation = time.perf_counter()
            curve = load_curve(path, item['product'], item['tic'])
            t, flux, error, sector = (curve[k] for k in ('time', 'flux', 'error', 'sector'))
            trend = detrend(t, flux, sector, 2., np.zeros(len(t), dtype=bool))
            good = search_cadences(flux / trend)
            tx, fy, er = bin_series(t[good], (flux / trend)[good], (error / trend)[good])
            span = float(np.ptp(t)); pmin, pmax = .5, min(15., span / 2)
            native = float(np.median(np.diff(t)[np.diff(t) > 0]))
            durations = np.unique(np.clip(np.array([1.,2.,3.,4.5,6.])/24, max(1/24, 2*native), pmin*.35))
            durations = durations[(durations > 0) & (durations < pmin)]
            df = durations.min() / span**2 * 2
            periods = 1 / np.linspace(1/pmax, 1/pmin, max(100, int(np.ceil((1/pmin-1/pmax)/df))+1))
            record = {'input_id': item['id'], 'input_sha256': item['sha256'], 'search_arrays_sha256': digest(b''.join(a.astype('<f8').tobytes() for a in (tx,fy,er))),
                      'native_cadences': len(t), 'search_bins': len(tx), 'bounds_days': [pmin,pmax], 'duration_hours': (durations*24).tolist(),
                      'prepare_wall_seconds': time.perf_counter()-preparation, 'repetitions': []}
            output['records'].append(record)
            for iteration in range(args.repeats):
                wall, cpu = time.perf_counter(), time.process_time()
                result = evaluate(args.child, tx, fy, er, periods, durations, df, (pmin,pmax))
                record['repetitions'].append({**result, 'iteration': iteration, 'wall_seconds': time.perf_counter()-wall, 'cpu_seconds': time.process_time()-cpu})
                save(destination, output)
        output['state'] = 'complete'
    except (ImportError, ModuleNotFoundError) as exc:
        output.update(state='unavailable', reason=str(exc))
    except Exception as exc:
        output.update(state='failed', reason=f'{type(exc).__name__}: {exc}')
    output['process_wall_seconds'] = time.perf_counter() - started
    save(destination, output)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--source',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--engines',nargs='+',choices=ENGINES,default=list(ENGINES))
    parser.add_argument('--partition',choices=('development','tuning','sealed-test'),default='development')
    parser.add_argument('--limit',type=int,default=3)
    parser.add_argument('--repeats',type=int,default=3)
    parser.add_argument('--timeout',type=int,default=180)
    parser.add_argument('--child',choices=ENGINES)
    args=parser.parse_args()
    if not 1 <= args.limit <= 500 or not 1 <= args.repeats <= 10 or not 1 <= args.timeout <= 3600:
        parser.error('Limit 1–500, repeats 1–10 and timeout 1–3600 seconds required')
    args.output.mkdir(parents=True,exist_ok=True)
    if args.child:
        child(args); return
    outcomes=[]
    for engine in args.engines:
        env={**os.environ, 'OPENBLAS_NUM_THREADS':'1', 'OMP_NUM_THREADS':'1', 'MKL_NUM_THREADS':'1',
             'NUMBA_NUM_THREADS':'1', 'MPLBACKEND':'Agg', 'NUMBA_CACHE_DIR':str(args.output / 'jit-cache'),
             'EXORELAY_WORK_ROOT':str(args.output / 'work')}
        command=[sys.executable,__file__,'--manifest',str(args.manifest),'--source',str(args.source),'--output',str(args.output),
                 '--partition',args.partition,'--limit',str(args.limit),'--repeats',str(args.repeats),'--child',engine]
        with (args.output / (engine+'.log')).open('w') as log:
            try:
                run=subprocess.run(command,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=args.timeout)
                outcome={'engine':engine,'returncode':run.returncode}
                result=args.output / (engine+'.json')
                if result.exists(): outcome['state']=json.loads(result.read_text())['state']
            except subprocess.TimeoutExpired:
                outcome={'engine':engine,'state':'timed_out','timeout_seconds':args.timeout}
        outcomes.append(outcome);save(args.output/'outcomes.json',outcomes)
        print(engine,outcome,flush=True)


if __name__=='__main__':
    main()
