#!/usr/bin/env python3
"""Replay retained investigation evidence into reviewable handoffs, offline.

Writes only a new output tree. Original reports/classifications remain unchanged.
An incomplete case is reported as a failure, never replaced by a nicer example.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import time
from uuid import UUID

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'services/worker'))


def main():
    from app.discovery.dossier import write
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--evidence',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    if a.output.exists():raise ValueError('Use a new handoff directory.')
    a.output.mkdir(parents=True);records=[];start=time.monotonic()
    receipt_path=a.evidence/'receipt.json'
    if receipt_path.is_file():
        selected=json.loads(receipt_path.read_text())['items']
        paths=[a.evidence/str(UUID(r['job_id']))/'investigation.json' for r in selected]
    else:
        paths=sorted(a.evidence.glob('*/investigation.json'))
    for path in paths:
        row={'job_id':path.parent.name};before=hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            report=json.loads(path.read_text());tic=str(report['tic']);rank=report['rank']
            if not tic.isdigit():raise ValueError('Invalid target identity')
            result=json.loads((path.parent/f'result-{tic}.json').read_text())
            candidate=next(c for c in result['candidates'] if c['rank']==rank)
            job=json.loads((path.parent/'job.json').read_text())
            request={**job,'source_hash':report['source_sha256']}
            out=a.output/path.parent.name;out.mkdir()
            for name in ('investigation.json',f'result-{tic}.json','source-check.json','archive-checks.json','validation-input.json'):
                src=path.parent/name
                if src.is_file():shutil.copy2(src,out/name)
            try:previous=a.evidence/str(UUID(job['reuse_job']))
            except (ValueError,TypeError,KeyError,AttributeError):previous=None
            d=write(out,request,result,candidate,report,previous)
            state_keys=('state','science_state','novelty_verified','planet_validated')
            if any(d.get(k)!=report.get(k,False if k in {'novelty_verified','planet_validated'} else None) for k in state_keys):
                raise ValueError('A scientific classification changed during handoff')
            if d['checks']!=report['checks']:raise ValueError('A check changed during handoff')
            if hashlib.sha256(path.read_bytes()).hexdigest()!=before:raise ValueError('Original report changed')
            row.update(state='complete',tic=tic,rank=rank,scientific_classifications_preserved=True,
                       original_report_sha256=before,open_questions=len(d['unresolved_questions']),
                       preserved_period_alternatives=len((d['joint_period_assessment'] or {}).get('alternatives',[])))
        except Exception as exc:
            row.update(state='failed',error=str(exc))
        records.append(row)
    receipt={'schema':1,'cases':records,'elapsed_seconds':time.monotonic()-start,
             'script_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
             'interpretation':'Evidence assembly and classification-preservation replay; not new scientific validation.'}
    (a.output/'receipt.json').write_text(json.dumps(receipt,indent=2))
    lines=['# Investigation handoffs','',receipt['interpretation'],'']
    lines.extend(f"- [TIC {r.get('tic','unknown')} — signal {r.get('rank','?')}]({r['job_id']}/dossier.md)" for r in records if r['state']=='complete')
    (a.output/'index.md').write_text('\n'.join(lines)+'\n')
    print('Complete',sum(r['state']=='complete' for r in records),'failed',sum(r['state']=='failed' for r in records))
    if any(r['state']=='failed' for r in records):raise SystemExit(1)


if __name__=='__main__':main()
