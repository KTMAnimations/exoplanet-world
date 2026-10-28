#!/usr/bin/env python3
"""Replay corrected scoring on immutable completed numerical results.

Only the explicit historical normalized-reference adapter error is recoverable.
Search/fit failures remain failures. Original reports and scientific measurements
are never rewritten. All FITS and retained timestamp hashes must match.
"""
import argparse
from collections import Counter
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('paired',ROOT/'scripts/benchmark-discovery-paired.py')
paired=importlib.util.module_from_spec(spec);spec.loader.exec_module(paired)


def main():
    import numpy as np
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('manifest','report','source','output'):p.add_argument('--'+name,type=Path,required=True)
    a=p.parse_args();manifest=json.loads(a.manifest.read_text());report=json.loads(a.report.read_text())
    if report['manifest_sha256']!=paired.sha(a.manifest.read_bytes()):raise ValueError('Manifest mismatch')
    hashes=paired.source_hashes(a.source)
    if any(hashes.get(k)!=v for k,v in report['source_sha256'].items()):raise ValueError('Scientific source changed')
    sys.path.insert(0,str(a.source/'services/worker'));from app.discovery import science
    cases={c['id']:c for c in manifest['cases']};inputs={i['id']:i for i in manifest['inputs']}
    coverage={};corrected=0
    for r in report['cases']:
        if r['state']!='complete' and r.get('error')!="KeyError: 'pl_orbper'":continue
        item=inputs[r['input_id']]
        if item['id'] not in coverage:
            path=Path(item['path'])
            if paired.sha(path.read_bytes())!=item['sha256']:raise ValueError('FITS changed')
            coverage[item['id']]=science.load_curve(path,item['product'],item['tic'])['time']
        t=coverage[item['id']]
        if paired.sha(t.astype('<f8').tobytes())!=r['coverage_times_sha256']:raise ValueError('Timestamp mask changed')
        if cases[r['id']].get('references'):
            scores=[]
            for reference in cases[r['id']]['references']:
                truth=paired.reference_truth(reference)
                grades=[paired.grade_signal(c,truth,t) for c in r['candidates']]
                probe=paired.grade_signal({'period_days':truth['period_days'],'epoch_btjd':truth['epoch_btjd']},truth,t)
                scores.append({'name':reference.get('pl_name',reference.get('name')),'label':reference['label'],
                    'truth':truth,'eligible':probe['common_search_scope'],'covered_events':probe['covered_events'],
                    'strict_detection':any(g['strict_detection'] for g in grades),'grades':grades,
                    'retained':paired.retained_status([c for c,g in zip(r['candidates'],grades) if g['strict_detection']]) if report['vet_matched'] else None})
            r['references']=scores
            if r['state']!='complete':
                r['rescored_original_error']=r.pop('error');r['rescored_original_state']=r['state'];r['state']='complete';corrected+=1
        if r['kind']=='injection' and r.get('truth') and report['vet_matched']:
            grades=[paired.grade_signal(c,r['truth'],t) for c in r['candidates']]
            r['grades']=grades
            r['strict_detection']=any(g['strict_detection'] for g in grades)
            r['retained']=paired.retained_status([c for c,g in zip(r['candidates'],grades) if g['strict_detection']])
    report['rescoring']={'original_report_sha256':paired.sha(a.report.read_bytes()),
        'original_scorer_sha256':report['scorer_sha256'],'adapter_errors_corrected':corrected,
        'replay_script_sha256':paired.sha(Path(__file__).read_bytes()),
        'policy':'Only scoring replayed; original numerical measurements, source and timestamp masks remain unchanged.'}
    report['scorer_sha256']=paired.sha(Path(paired.__file__).read_bytes())
    report['states']=dict(Counter(r['state'] for r in report['cases']))
    paired.write(a.output,report);print(report['states'],'adapter corrections:',corrected)


if __name__=='__main__':main()
