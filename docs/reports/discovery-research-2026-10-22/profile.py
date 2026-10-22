#!/usr/bin/env python3
"""Isolated profiling experiment; no production jobs. See output limitations.

Arguments: source snapshot root, input/output directory.
Uses verified archive FITS already downloaded by the investigation. Headless
variant is derived from the pinned report function by removing figure statements
only. It retains numerical vetting and compares every resulting vetting field.
"""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', NUMEXPR_NUM_THREADS='1', MPLBACKEND='Agg')
import ast, copy, csv, hashlib, importlib.metadata, inspect, json, pathlib, platform, statistics, sys, time
from unittest.mock import patch

source, out = map(pathlib.Path, sys.argv[1:3])
os.environ['EXORELAY_WORK_ROOT'] = str(out / 'work')
sys.path.insert(0, str(source / 'services/worker'))
started = time.perf_counter()
import numpy as np
from app.discovery import science, reports, archive
from matplotlib.figure import Figure
from leo_vetter.main import TCELightCurve
import_seconds = time.perf_counter() - started

tree = ast.parse(inspect.getsource(reports.build_reports))
fun = tree.body[0]
fun.name = 'headless_reports'
with_node = next(n for n in fun.body if isinstance(n, ast.With))
loop = next(n for n in with_node.body if isinstance(n, ast.For))
new_body = []
for n in loop.body:
    if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'rank' for t in n.targets):
        new_body.append(n)
    elif isinstance(n, ast.Assign) and any(isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant) and t.slice.value == 'figures' for t in n.targets):
        n.value = ast.List(elts=[], ctx=ast.Load()); new_body.append(n)
    elif isinstance(n, ast.Assign) and any(isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant) and t.slice.value == 'vetting' for t in n.targets):
        new_body.append(n)
    elif isinstance(n, ast.Try):
        n.body = [x for x in n.body if not (isinstance(x, ast.Try) and 'plot_summary' in ast.unparse(x))]
        new_body.append(n)
loop.body = new_body
with_node.body = [loop]
ast.fix_missing_locations(tree)
namespace = dict(reports.__dict__)
exec(compile(tree, '<headless-experiment>', 'exec'), namespace)
headless = namespace['headless_reports']
(out/'headless-prototype.py').write_text(ast.unparse(tree)+'\n')

stellar = json.loads((out/'stellar-reference.json').read_text())['rows'] if (out/'stellar-reference.json').exists() else []
summary = {'commit':'8ec6740d0a2d901ebcb8da2331fe6c6e148298d6','platform':platform.platform(),'machine':platform.machine(),'python':sys.version,'import_seconds':import_seconds,
 'versions':{p:importlib.metadata.version(p) for p in ['numpy','scipy','astropy','lightkurve','leo-vetter','matplotlib','batman-package']},
 'limitations':['Three selected known-planet hosts; profiling only, not a recovery benchmark.', 'Apple M4 Pro; not production Linux ARM64 host.', 'No live catalogue, scheduler, additional-sector/joint fits in these timings.', 'Stellar inputs are NASA Exoplanet Archive pscomppars, not the production TIC query.', 'Full/headless repeats run warm with balanced alternating order; no end-to-end speedup is inferred.', 'Headless AST prototype removes charts only and is not a production patch.'], 'cases':[]}

for case_index,tic in enumerate(['231663901','261136679','259377017']):
    fixture=json.loads((out/f'{tic}-inputs.json').read_text())
    row=next((r for r in stellar if r['tic_id']==f'TIC {tic}'),{})
    star={k:row.get(v) for k,v in {'teff':'st_teff','logg':'st_logg','radius':'st_rad','mass':'st_mass','metallicity':'st_met','teff_error':'st_tefferr1','radius_error':'st_raderr1','mass_error':'st_masserr1'}.items()}
    assert all(star[k] is not None for k in ['teff','logg','radius','mass']), 'Full stellar inputs needed for comparable profiling'
    job=out/f'profile-{tic}';job.mkdir(exist_ok=True)
    t0=time.perf_counter(); curve=science.load_curve(out/f'{tic}.fits', fixture['product'],tic);load_s=time.perf_counter()-t0
    known={'signals':[], 'checks':[{'source':'LOCAL PROFILING ONLY','status':'checked'}], 'exofop_url':f'https://exofop.ipac.caltech.edu/tess/target.php?id={tic}'}
    options={'period_min':.5,'period_max':15.,'trend_days':2.,'mask_known':False}
    component={};calls={}
    def timed(label, fn):
        def call(*a,**k):
            ts=time.perf_counter()
            try:return fn(*a,**k)
            finally:component[label]=component.get(label,0)+time.perf_counter()-ts;calls[label]=calls.get(label,0)+1
        return call
    def progress(percent,message,*args):archive.atomic_json(job/'progress.json',{'progress':percent,'message':message})
    with patch.object(science.BoxLeastSquares,'power',timed('bls_power',science.BoxLeastSquares.power)), patch.object(science,'detrend',timed('detrend',science.detrend)):
        t0=time.perf_counter();result=science.search([curve],known,options,timed('progress_write',progress));search_s=time.perf_counter()-t0
    search_components, search_calls = dict(component), dict(calls)
    rows=np.asarray(list(result.pop('csv_data')))
    t0=time.perf_counter()
    with (job/f'curve-{tic}.csv').open('w') as f:
        w=csv.writer(f);w.writerow(result['columns']);w.writerows(rows)
    csv_s=time.perf_counter()-t0
    result.update(tic=tic,star=star,known=known,products=[curve['metadata']])
    report_runs=[];reference_vetting=None
    for mode in (['full','headless','headless','full'] if case_index%2==0 else ['headless','full','full','headless']):
        clone=copy.deepcopy(result);component={};calls={}
        with patch.object(Figure,'savefig',timed('savefig',Figure.savefig)),patch.object(TCELightCurve,'compute_flux_metrics',timed('flux_metrics',TCELightCurve.compute_flux_metrics)),patch.object(reports,'stellar_inputs',timed('stellar_inputs',reports.stellar_inputs)):
            t0=time.perf_counter();(reports.build_reports if mode=='full' else headless)(job,clone);elapsed=time.perf_counter()-t0
        vetting=[c['vetting'] for c in clone['candidates']]
        if reference_vetting is None:reference_vetting=vetting
        equality=vetting==reference_vetting
        assert equality,'Numerical vetting changed'
        report_runs.append({'mode':mode,'seconds':elapsed,'components_seconds':component,'calls':calls,'vetting_identical':equality})
        print(tic,mode,round(elapsed,3),component,flush=True)
    formats=[]
    for fmt in ['csv','npy','npz']:
        path=job/f'cadence-storage.{fmt}'
        ws=[];rs=[]
        for repeat in range(3):
            t0=time.perf_counter()
            if fmt=='csv':
                with path.open('w') as f:
                    w=csv.writer(f);w.writerow(result['columns']);w.writerows(rows)
            elif fmt=='npy':np.save(path,rows,allow_pickle=False)
            else:np.savez_compressed(path,data=rows)
            ws.append(time.perf_counter()-t0);t0=time.perf_counter()
            if fmt=='csv':restored=np.genfromtxt(path,delimiter=',',skip_header=1)
            elif fmt=='npy':restored=np.load(path,allow_pickle=False)
            else:
                with np.load(path,allow_pickle=False) as z:restored=z['data']
            rs.append(time.perf_counter()-t0)
            assert np.array_equal(rows,restored,equal_nan=True)
        formats.append({'format':fmt,'bytes':path.stat().st_size,'write_seconds_median':statistics.median(ws),'read_seconds_median':statistics.median(rs),'lossless_float64_roundtrip':True})
    rec={'tic':tic,'input_sha256':fixture['sha256'],'cadences':len(rows),'load_seconds':load_s,'search_seconds':search_s,'csv_write_seconds':csv_s,'search_components_seconds':search_components,'search_component_calls':search_calls,'reports':report_runs,'storage':formats,
         'candidates':[{'period_days':c['period_days'],'snr':c['snr'],'transits':c['transits']} for c in result['candidates']],
         'full_report_median_seconds':statistics.median(r['seconds'] for r in report_runs if r['mode']=='full'),'headless_report_median_seconds':statistics.median(r['seconds'] for r in report_runs if r['mode']=='headless')}
    summary['cases'].append(rec)
    (out/'profile.json').write_text(json.dumps(summary,indent=2))
print('PROFILE',out/'profile.json',flush=True)
