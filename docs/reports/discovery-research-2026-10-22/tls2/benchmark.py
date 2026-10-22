"""Bounded local BLS/TLS2 timing experiment; never contacts production.

Run with /tmp/exorelay-local-tests/bin/python benchmark.py.
The TLS package is installed --no-deps in this directory, not in that env.
"""
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
SOURCE = Path(os.environ['EXORELAY_RESEARCH_SOURCE'])
DATA = Path(os.environ['EXORELAY_RESEARCH_DATA'])
TIC = '261136679'


def child(mode):
    sys.path.insert(0, str(ROOT / 'packages'))
    sys.path.insert(0, str(SOURCE / 'services/worker'))
    start = time.perf_counter()
    import numpy as np
    from astropy.timeseries import BoxLeastSquares
    from app.discovery.science import load_curve, detrend, search_cadences, bin_series
    import_seconds = time.perf_counter() - start
    metadata = json.loads((DATA / f'{TIC}-inputs.json').read_text())
    path = DATA / f'{TIC}.fits'
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    assert sha == metadata['sha256']
    start = time.perf_counter()
    curve = load_curve(path, metadata['product'], TIC)
    t, original, e, sectors = (curve[k] for k in ('time', 'flux', 'error', 'sector'))
    span = float(np.ptp(t))
    pmin, pmax = .5, min(15., span / 2)
    native_cadence = float(np.median(np.diff(t)[np.diff(t) > 0]))
    trend = detrend(t, original, sectors, 2., np.zeros(len(t), dtype=bool))
    flux, errors = original / trend, e / trend
    valid = search_cadences(flux)
    tx, fy, er = bin_series(t[valid], flux[valid], errors[valid])
    prep_seconds = time.perf_counter() - start
    arrays_hash = hashlib.sha256(b''.join(a.astype('<f8').tobytes() for a in (tx,fy,er))).hexdigest()
    result = {
        'mode': mode, 'source_sha': '8ec6740d0a2d901ebcb8da2331fe6c6e148298d6',
        'tic': TIC, 'fits_sha256': sha, 'search_arrays_sha256': arrays_hash,
        'native_retained_cadences': len(t), 'search_bins': len(tx),
        'period_min': pmin, 'period_max': pmax, 'native_span_days': span,
        'initial_preprocessing': 'pinned load_curve + detrend 2d + search_cadences + weighted 5min bins',
        'initial_import_seconds': import_seconds, 'prepare_seconds': prep_seconds,
        'python': sys.version, 'platform': platform.platform(),
        'cpu': platform.processor(), 'numpy': np.__version__,
        'numba_cache_initially_empty': os.environ.get('EXORELAY_TLS2_CACHE_EMPTY') == '1',
        'repetitions': [],
    }
    out = ROOT / f'{mode}.json'
    def save():
        out.write_text(json.dumps(result, indent=2, allow_nan=False))
    if mode == 'bls':
        durations = np.unique(np.clip(np.array([1.,2.,3.,4.5,6.])/24,
            max(1/24,2*native_cadence),pmin*.35))
        durations = durations[(durations < pmin) & (durations > 0)]
        df = min(durations) / span**2 * 2
        count = int(np.ceil((1/pmin-1/pmax)/df))+1
        periods = 1/np.linspace(1/pmax,1/pmin,max(100,count))
        result['durations_hours'] = (durations*24).tolist()
        result['trial_periods'] = len(periods)
        result['refinement_trial_periods'] = 1001
        result['statistic'] = 'Astropy BoxLeastSquares objective=snr; oversample=10, local refinement=20'
        for iteration in range(4):
            start = time.perf_counter()
            model = BoxLeastSquares(tx,fy,er)
            best = None
            for offset in range(0,len(periods),512):
                section=model.power(periods[offset:offset+512],durations,objective='snr',oversample=10)
                idx=int(np.argmax(section.power))
                if best is None or section.power[idx]>best[0]:
                    best=(float(section.power[idx]),float(section.period[idx]))
            local=1/np.linspace(max(1/pmax,1/best[1]-2*df),min(1/pmin,1/best[1]+2*df),1001)
            refined=model.power(local,durations,objective='snr',oversample=20)
            idx=int(np.argmax(refined.power))
            elapsed=time.perf_counter()-start
            result['repetitions'].append({'iteration':iteration,'seconds':elapsed,
                'period_days':float(refined.period[idx]),'epoch_btjd':float(refined.transit_time[idx]),
                'duration_days':float(refined.duration[idx]),'depth':float(refined.depth[idx]),
                'score':float(refined.power[idx])})
            save()
            print(mode,iteration,elapsed,flush=True)
    else:
        start = time.perf_counter()
        from transitleastsquares import transitleastsquares, tls_constants, version
        result['tls_import_seconds']=time.perf_counter()-start
        result['tls_version']=version.TLS_VERSIONING
        backend = 'fused' if mode=='tls-fused' else 'fused-pl'
        options=dict(period_min=pmin,period_max=pmax,n_transits_min=2,
            use_threads=1,show_progress_bar=False,verbose=False,backend=backend)
        result['options']=options
        result['default_stellar_priors']={k:getattr(tls_constants,k) for k in
            ('R_STAR','M_STAR','R_STAR_MIN','R_STAR_MAX','M_STAR_MIN','M_STAR_MAX','DEFAULT_U')}
        result['statistic']='TLS SDE with physical transit template, own optimal period/duration grids; default solar density and limb darkening, no catalog ephemeris'
        result['backend_is_approximate']=backend!='fused'
        for iteration in range(4):
            start=time.perf_counter()
            model=transitleastsquares(tx,fy,er,verbose=False)
            found=model.power(**options)
            elapsed=time.perf_counter()-start
            result['trial_periods']=len(found.periods)
            result['repetitions'].append({'iteration':iteration,'seconds':elapsed,
                'period_days':float(found.period),'epoch_btjd':float(found.T0),
                'duration_days':float(found.duration),'depth':float(found.depth),
                'score':float(found.SDE),'snr':float(found.snr)})
            save()
            print(mode,iteration,elapsed,flush=True)
    return result


def driver():
    outcomes=[]
    for mode in ('bls','tls-fused','tls-default'):
        env=os.environ.copy()
        for name in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS','VECLIB_MAXIMUM_THREADS','NUMBA_NUM_THREADS'):
            env[name]='1'
        env['NUMBA_CACHE_DIR']=str(ROOT / f'cache-{mode}')
        cache=Path(env['NUMBA_CACHE_DIR'])
        env['EXORELAY_TLS2_CACHE_EMPTY']='1' if not cache.exists() or not any(cache.rglob('*')) else '0'
        env['MPLCONFIGDIR']=str(ROOT / 'mpl')
        started=time.perf_counter()
        try:
            run=subprocess.run([sys.executable,__file__,mode],env=env,capture_output=True,text=True,timeout=120)
            outcomes.append({'mode':mode,'exit_code':run.returncode,'wall_seconds':time.perf_counter()-started})
            (ROOT/f'{mode}.log').write_text(run.stdout+'\n'+run.stderr)
            print(mode,run.returncode,run.stdout,flush=True)
        except subprocess.TimeoutExpired as exc:
            outcomes.append({'mode':mode,'timed_out':True,'wall_seconds':time.perf_counter()-started})
            (ROOT/f'{mode}.log').write_text(str(exc.stdout)+'\n'+str(exc.stderr))
            print(mode,'timed out after120seconds',flush=True)
        (ROOT/'outcomes.json').write_text(json.dumps(outcomes,indent=2))
    print(json.dumps(outcomes,indent=2),flush=True)


if __name__=='__main__':
    if len(sys.argv)==1:
        driver()
    else:
        child(sys.argv[1])
