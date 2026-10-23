#!/usr/bin/env python3
import sys, os, pathlib, tempfile, time, json, argparse, hashlib
from unittest.mock import patch
import numpy as np
from astropy.timeseries import BoxLeastSquares as Original
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'services/worker'))
from app.discovery import science, legacy_search, cadence, bls, search_cache
parser=argparse.ArgumentParser(description='Offline paired search-only replay; preserves source cadence evidence')
parser.add_argument('curves', type=pathlib.Path, nargs='+', help='Retained curve-*-enhanced.npz files with their manifests/results')
parser.add_argument('--output', type=pathlib.Path, required=True)
args=parser.parse_args()
paths=args.curves
def normalize(v):
 if isinstance(v,dict):return {k:normalize(x) for k,x in v.items()}
 if isinstance(v,np.ndarray):return v.tolist()
 if isinstance(v,(list,tuple)):return [normalize(x) for x in v]
 if isinstance(v,np.generic):return v.item()
 return v
with tempfile.TemporaryDirectory(prefix='discovery-bls-replay-') as temporary, patch.dict(os.environ,{'EXOPLANET_WORLD_WORK_ROOT':temporary}):
 assert bls.kernel() is not None
 rows=[]
 for path in paths:
  d=cadence.read_table(path);curves=[]
  for sector in np.unique(d['sector']):
   m=d['sector']==sector; original=d['corrected_normalized'][m];detrended=d['detrended_normalized'][m]
   curves.append({'time':d['time_btjd'][m],'flux':original,'raw':d['raw_normalized'][m],'error':d['flux_error'][m]*original/detrended,'sector':d['sector'][m], 'metadata':{'input_cadences':int(m.sum()),'retained_cadences':int(m.sum())}})
  result=json.loads(next(path.parent.glob('result-*.json')).read_text());known=result['known']
  options={**result['options'],'reference_sectors':[int(curves[-1]['sector'][0])]}
  paired=[];times=[]
  for engine in (Original,bls.BoxLeastSquares):
   with patch.object(science,'BoxLeastSquares',engine),patch.object(legacy_search,'BoxLeastSquares',engine),patch.object(search_cache,'cached_enhanced_search',side_effect=lambda c,k,o,p,compute:compute(c,k,o,p)):
    start=time.process_time();out=science.search(curves,known,options,lambda *_:None);elapsed=time.process_time()-start
    encoded=json.dumps(normalize(out),sort_keys=True,allow_nan=False);paired.append(encoded);times.append(elapsed)
    print(path.parent.parent.name,engine.__module__,round(elapsed,4),'candidates',len(out['candidates']),'trials',out['trial_periods'],flush=True)
  assert paired[0]==paired[1], 'Full scientific output differs'
  row={'job':path.parent.parent.name,'curve_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'cadences':len(d),'sectors':len(curves),'upstream_cpu':times[0],'optimized_cpu':times[1],'speedup':times[0]/times[1],'exact_all_outputs':True};rows.append(row);print(json.dumps(row),flush=True)
 args.output.write_text(json.dumps({'scope':'Full reference and expanded search replay on identical retained cadence tables; numerical LEO, acquisition and sync excluded. Original errors reconstructed from retained trend; reference is latest sector.','cases':rows},indent=2)+'\n')
