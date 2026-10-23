#!/usr/bin/env python3
"""Evaluate an explicitly scoped review policy without rerunning photometry.

A CHI-only concern may be retained for human follow-up when every other published
LEO flux check completed clearly and post-filter event count/significance pass.
It never becomes a flux pass or a planet classification. The native LEO verdict
is retained. This script does not modify application policy or scientific files.
"""
import argparse
from collections import Counter
import hashlib
import json
import math
import re
from pathlib import Path

TESTS = {'weak','invalid_transits','bad_shape','non_unique','chases','dmm','single_event','bad_fit','sinusoidal',
         'unphysical_duration','asymmetric','chi','data_gapped','odd_even','vshaped','large','secondary'}
POLICY = 'chi-only-followup-study-v1'


def chi_only(vet):
    checks = vet.get('checks', [])
    if len(checks) != len(TESTS) or {c.get('test') for c in checks} != TESTS:
        return False
    if {c['test'] for c in checks if c['status']=='concern'} != {'chi'}:
        return False
    if any(c['status']!='clear' for c in checks if c['test']!='chi'):
        return False
    metrics, thresholds = vet.get('metrics', {}), vet.get('thresholds', {})
    values = [metrics.get('new_N_transit'), metrics.get('new_MES'), thresholds.get('N_transit'), thresholds.get('MES')]
    if any(not isinstance(v,(int,float)) or not math.isfinite(v) for v in values):
        return False
    events,strength,min_events,min_strength = values
    return min_events>=3 and min_strength>0 and events>=min_events and strength>=min_strength


def wilson(success,total):
    if not total:return None
    z=1.95996398454;p=success/total;d=1+z*z/total
    mid=(p+z*z/(2*total))/d
    half=z*math.sqrt(p*(1-p)/total+z*z/(4*total*total))/d
    return [max(0,mid-half),min(1,mid+half)]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--name',default='baseline-single-sector')
    parser.add_argument('--partition',choices=['development','tuning','sealed-test'],default='development')
    parser.add_argument('--freeze',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    own_hash=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    if args.partition=='sealed-test':
        if not args.freeze:parser.error('Sealed evaluation requires a previously frozen experiment descriptor.')
        frozen=json.loads(args.freeze.read_text())
        if frozen.get('evaluator_sha256')!=own_hash or frozen.get('policy')!=POLICY:
            parser.error('Evaluator/policy differs from the frozen experiment.')
    digest=hashlib.sha256()
    rows=[]
    with (args.root/(args.name+'.jsonl')).open('rb') as stream:
        for line in stream:
            if not line.endswith(b'\n'): break
            digest.update(line)
            split=re.search(rb'"partition"\s*:\s*"([^"\s]+)"',line[:300])
            if not split: raise ValueError('Record lacks its declared TIC partition.')
            if split.group(1).decode()!=args.partition: continue
            row=json.loads(line)
            candidates=[]
            for candidate in row.get('candidates',[]):
                vet=candidate.get('vetting',{})
                candidates.append({'rank':candidate['rank'],'vetting':{'status':vet.get('status'),
                    'checks':[{'test':c['test'],'status':c['status']} for c in vet.get('checks',[])],
                    'metrics':{k:vet.get('metrics',{}).get(k) for k in ['new_N_transit','new_MES']},
                    'thresholds':{k:vet.get('thresholds',{}).get(k) for k in ['N_transit','MES']}}})
            rows.append({'tic':row['tic'],'state':row['state'],'scores':row.get('scores',[]),
                'references':[{'toi':r['toi'],'tfopwg_disp':r.get('tfopwg_disp')} for r in row['references']],
                'candidates':candidates})
    if len({r['tic'] for r in rows})!=len(rows):raise ValueError('Duplicate TIC outcomes in experiment.')
    output={'policy':POLICY,'evaluator_sha256':own_hash,'input_sha256':digest.hexdigest(),
        'partition':args.partition,'processed_hosts':len(rows),'states':dict(Counter(r['state'] for r in rows)),
        'scope':'Only processed records. Exact period/epoch recovery follows frozen search scoring. CHI concerns retained for follow-up never become clear flux tests.', 'groups':{}}
    for name, dispositions in [('confirmed-known',{'CP','KP'}),('unconfirmed',{'PC','APC'}),('labelled-false-signals',{'FP','FA'})]:
        group=[]
        for row in rows:
            scores={s['toi']:s for s in row.get('scores',[])}
            candidates={c['rank']:c for c in row.get('candidates',[])}
            for truth in row['references']:
                if truth.get('tfopwg_disp') not in dispositions:continue
                score=scores.get(truth['toi'],{})
                matched=[candidates[rank] for rank in score.get('matched_ranks',[]) if rank in candidates]
                baseline=any(c.get('vetting',{}).get('status')!='concern' for c in matched)
                proposed=baseline or any(chi_only(c.get('vetting',{})) for c in matched)
                group.append({'within_scope_observed':bool(score.get('scorable') and score.get('within_declared_search') and score.get('observable_periodic')),
                    'detected':bool(score.get('recovered')),'baseline_review':baseline,'proposed_review':proposed,
                    'flux_clear':bool(score.get('flux_clear'))})
        metrics={}
        for scope, values in [('all_processed_signals',group),('in_range_with_two_covered_events',[g for g in group if g['within_scope_observed']])]:
            metrics[scope]={'total':len(values),**{key:sum(v[key] for v in values) for key in ['detected','baseline_review','proposed_review','flux_clear']}}
            for key in ['detected','baseline_review','proposed_review']:
                metrics[scope][key+'_wilson95']=wilson(metrics[scope][key],len(values))
        output['groups'][name]=metrics
    controls=args.root/'controls-baseline.jsonl'
    if controls.exists():
        summary={'processed_hosts':0,'complete':0,'baseline_review':0,'proposed_review':0,'flux_clear':0,
            'scope':'TOI-unreported background stars; not certified negatives. Single-sector inventory strata are explicitly limited.'}
        with controls.open('rb') as stream:
            for line in stream:
                if not line.endswith(b'\n'): break
                split=re.search(rb'"partition"\s*:\s*"([^"\s]+)"',line[:300])
                if not split or split.group(1).decode()!=args.partition:continue
                record=json.loads(line)
                candidates=record.get('candidates',[])
                summary['processed_hosts']+=1
                summary['complete']+=record['state']=='complete'
                summary['baseline_review']+=any(c.get('vetting',{}).get('status')!='concern' for c in candidates)
                summary['proposed_review']+=any(c.get('vetting',{}).get('status')!='concern' or chi_only(c.get('vetting',{})) for c in candidates)
                summary['flux_clear']+=any(c.get('vetting',{}).get('status')=='clear' for c in candidates)
        output['background_controls']=summary
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(output,indent=2,allow_nan=False)+'\n')
    print(json.dumps(output,indent=2,allow_nan=False))


if __name__=='__main__':main()
