import collections, hashlib, json, statistics, subprocess, sys
from pathlib import Path
SHA='8ec6740d0a2d901ebcb8da2331fe6c6e148298d6'
REPO=sys.argv[1]
raw=subprocess.check_output(['git','show',SHA+':docs/discovery-corpus-benchmark.json'],cwd=REPO)
s=json.loads(raw)
refs={(h['tic'],r['pl_name']):r for h in s['selected_references'] for r in h['references']}
out={'source_commit':SHA,'source_file':'docs/discovery-corpus-benchmark.json','source_sha256':hashlib.sha256(raw).hexdigest(),'scope':'Post-hoc audit of saved benchmark evidence; no new searches or scientific fits run','diagnostic_near_match':'Period relative error <=0.005 and original epoch tolerance; diagnostic only, not a replacement success metric','arms':{}}
for arm in ['baseline','experiment']:
 counts=collections.defaultdict(collections.Counter)
 positives=[];negatives=[]
 for c in s[arm]['cases']:
  for p in c['planets']:
   r=refs[c['tic'],p['name']]
   matched=next((x for x in c['candidates'] if x['rank']==p.get('rank')),None)
   nearest=min(c['candidates'],key=lambda x:abs(x['period_days']/p['expected_period_days']-1)) if c['candidates'] else None
   row={'tic':c['tic'],'sector':c['sector'],'partition':c['partition'],'stratum':c['stratum'],**p,'reference_depth_ppm':r.get('depth_ppm'),'reference_duration_hours':r.get('pl_trandur'),'reference_tmag':r.get('sy_tmag'),'matched_candidate':matched,'nearest_period_candidate':nearest,'joint_statuses':c['followup']['joint']}
   if p['label']=='confirmed':
    row['diagnostic_near_match']=p.get('period_relative_error',1)<=.005 and p.get('epoch_consistent',False)
    positives.append(row)
    if not p['in_scope_with_two_events']:continue
    metrics={'eligible':1,'strict_initial':int(p['recovered']),'strict_initial_and_shortlisted':int(p['recovered'] and p['group']=='shortlist'),'strict_initial_and_monitoring':int(p['recovered'] and p['group']=='incomplete'),'strict_initial_and_screened':int(p['recovered'] and p['group']=='screened'),'strict_joint_refined':int(p['joint_refined_recovery']),'diagnostic_near_match':int(row['diagnostic_near_match'])}
    for key in ['all',c['partition'],c['stratum'],'2-covered-events' if p['covered_reference_events']==2 else '3plus-covered-events']:counts[key].update(metrics)
   elif p['label'] in ('false-positive','false-alarm'):negatives.append(row)
 out['arms'][arm]={'counts':dict(counts),'positive_references':positives,'negative_references':negatives,'elapsed_seconds':s[arm]['elapsed_seconds'],'saved_bytes':s[arm]['saved_bytes'],'cadence_seconds_counts':dict(collections.Counter(round(p['cadence_seconds']) for c in s[arm]['cases'] for p in c['products'])),'pipeline_counts':dict(collections.Counter(p['pipeline'] for c in s[arm]['cases'] for p in c['products']))}
a={c['tic']:c for c in s['baseline']['cases']};b={c['tic']:c for c in s['experiment']['cases']}
ratios=[a[t]['elapsed_seconds']/b[t]['elapsed_seconds'] for t in a]
out['timing_comparison']={'sum_of_case_wall_times_ratio':s['baseline']['elapsed_seconds']['sum']/s['experiment']['elapsed_seconds']['sum'],'median_paired_ratio':statistics.median(ratios),'min_paired_ratio':min(ratios),'max_paired_ratio':max(ratios),'caveat':'No stage timing/randomized order/cold-warm control; not a causal detrending speedup or deployment forecast.'}
Path(sys.argv[2]).write_text(json.dumps(out,indent=2)+'\n')
