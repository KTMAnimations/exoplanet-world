"""Published-default timing sensitivity on a fixed regression panel.

No search rerun, threshold change, or replacement of frozen scores. Reference
identity is unique TIC+period within 1%, independently of recovered hypotheses.
"""
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import sys

spec=importlib.util.spec_from_file_location('panel',Path(__file__).with_name('summarize-discovery-current-panel.py'))
panel=importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)
from app.discovery.timing_refinement import review_groups


def matches(candidate, reference):
    p=reference['period_days']
    delta=abs((candidate['epoch_btjd']-reference['epoch_btjd']+p/2)%p-p/2)
    return abs(candidate['period_days']/p-1)<=.001 and delta<=reference['duration_hours']/24


def run(folder):
    plan=json.loads((folder/'plan.json').read_text())
    published=json.loads((folder/'published-defaults.json').read_text())
    if any(r['default_flag']!=1 for r in published):raise ValueError('Non-default source')
    identities=[(r['tic_id'],r['pl_name']) for r in published]
    if len(identities)!=len(set(identities)):raise ValueError('Duplicate default planet identity')
    rows=[]
    for item in plan['items']:
        if item.get('cohort')!='positive':continue
        result=json.loads((folder/f"{item['tic']}-result.json").read_text())
        alerts=panel.alert_ranks(result)
        def grade(reference):
            ranks=[c['rank'] for c in result['candidates'] if matches(c,reference)]
            return {'matching_ranks':ranks,'selected_alert_ranks':sorted(set(ranks)&alerts)}
        for reference in item['references']:
            if reference.get('label')!=1:continue
            sources=[r for r in published if str(r['tic_id']).removeprefix('TIC').strip()==item['tic']
                     and isinstance(r.get('pl_orbper'),(float,int)) and math.isfinite(r['pl_orbper'])
                     and abs(r['pl_orbper']/reference['period_days']-1)<=.01]
            row={'tic':item['tic'],'frozen_reference':reference,'frozen_outcome':grade(reference)}
            if len(sources)!=1:
                row['state']='missing_or_ambiguous_published_identity'
            elif not isinstance(sources[0].get('pl_tranmid'),(float,int)) or not math.isfinite(sources[0]['pl_tranmid']) or sources[0]['pl_tranmid']<2400000:
                row['state']='missing_published_epoch'
            else:
                updated={**reference,'period_days':sources[0]['pl_orbper'],'epoch_btjd':sources[0]['pl_tranmid']-2457000}
                row.update(state='compared',source=sources[0],published_reference=updated,published_outcome=grade(updated))
            row['matching_group_representatives']=[{'origin_rank':origin,'selected_rank':selected['rank'],
                                                    'group_ranks':[c['rank'] for c in group],
                                                    'selected_alert':selected['rank'] in alerts}
                                                   for origin,selected,group in review_groups(result['candidates'])
                                                   if any(c['rank'] in row['frozen_outcome']['matching_ranks'] for c in group)]
            if 'published_outcome' in row:
                row['published_matching_group_representatives']=[
                    {'origin_rank':origin,'selected_rank':selected['rank'],
                     'group_ranks':[c['rank'] for c in group], 'selected_alert':selected['rank'] in alerts,
                     'matching_member_alert_ranks':[c['rank'] for c in group
                         if c['rank'] in row['published_outcome']['matching_ranks']
                         and c.get('covariance_review',{}).get('alert') is True]}
                    for origin,selected,group in review_groups(result['candidates'])
                    if any(c['rank'] in row['published_outcome']['matching_ranks'] for c in group)]
            rows.append(row)
    counts={}
    for mode in ('frozen','published'):
        # Unresolved rows retain their frozen reference; never drop a miss.
        outcomes=[r.get(mode+'_outcome',r['frozen_outcome']) for r in rows]
        counts[mode]={'references':len(rows),'matching_detection':sum(bool(o['matching_ranks']) for o in outcomes),
                      'matching_selected_alert':sum(bool(o['selected_alert_ranks']) for o in outcomes)}
    return {'scope':__doc__,'policy':f'All {len(rows)} positive references; unique default TIC+period within 1%; original durations preserved; unresolved unchanged. No best-fitting-publication selection.',
            'counts':counts,'references':rows,'sha256':{name:hashlib.sha256((folder/name).read_bytes()).hexdigest() for name in ('plan.json','published-defaults.json')},
            'auditor_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}


if __name__=='__main__':print(json.dumps(run(Path(sys.argv[1])),indent=2,allow_nan=False))
