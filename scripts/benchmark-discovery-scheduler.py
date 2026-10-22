#!/usr/bin/env python3
"""Read-only synthetic metadata benchmark against any source checkout.

No archive calls or real science jobs. The only writes are in a temporary runtime
and the requested JSON result. Startup reconstruction is timed separately.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import time


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--counts',default='100,1000,5000,10000')
    args=parser.parse_args()
    sys.path.insert(0,str(args.source.resolve()/'services/worker'))
    with tempfile.TemporaryDirectory(prefix='discovery-scheduler-benchmark-') as temporary:
        os.environ['EXORELAY_WORK_ROOT']=temporary
        from app.discovery import archive,survey,limits
        from app.discovery.manager import DiscoveryManager,SHARED_OWNER
        try: from app.discovery import ledger
        except ImportError: ledger=None
        manager=DiscoveryManager(); manager._legacy_reused=True
        base=Path(temporary)/'discovery'; shared=base/'shared'; entries=shared/'entries'; entries.mkdir(parents=True)
        actor='00000000-0000-4000-8000-000000000002'
        def forbidden(*args,**kwargs): raise AssertionError('Unexpected network operation')
        archive.request_bytes=forbidden; survey.observations=forbidden
        results=[]; previous=0
        for count in map(int,args.counts.split(',')):
            for i in range(previous,count):
                jid=f'00000000-0000-4000-8000-{i+10:012d}'; tic=str(i+1000000)
                folder=shared/'jobs'/jid; folder.mkdir(parents=True)
                (folder/'job.json').write_text(json.dumps({'id':jid,'owner':SHARED_OWNER,'shared':True,'survey':True,'state':'complete','created_at':i+1,'targets':[tic],'sectors':[1],'saved':{},'operation':'search'}))
                (folder/f'result-{tic}.json').write_text(json.dumps({'candidates':[],'known':{'checks':[]},'vetting_version':2,'created_at':time.time()}))
                (entries/f'{survey.entry_key(tic,1)}.json').write_text(json.dumps({'tic':tic,'sector':1,'job_id':jid,'state':'complete','signals':[{'tic':tic,'rank':1,'status':'concern','catalog_status':'checked','followup_eligible':False,'flux_status':'concern','catalog_class':'unmatched'}],'completed_at':i+1,'errors':{}}))
            previous=count
            startup=time.perf_counter()
            if ledger: ledger.reconcile()
            startup=time.perf_counter()-startup
            def pending(): archive.atomic_json(shared/'survey.json',{'state':'running','enabled':True,'pending':[{'tic':str(i+1000000),'sector':1} for i in range(50)],'page':1,'screened':count,'cycle':1,'schedule_turn':0})
            pending()
            operations={'ui_status':lambda:survey.status(actor),'manager_list':lambda:manager.list(SHARED_OWNER),
                        'all_jobs':manager.all_jobs,'evidence_bytes':limits.evidence_bytes,'advance_duplicate':lambda:survey.advance(manager)}
            if ledger: operations['manager_list_page50']=lambda:manager.list(SHARED_OWNER,limit=50)
            row={'jobs':count,'fixture_files':count*3+1,'startup_reconciliation_seconds':startup,'samples':{}}
            for name,operation in operations.items():
                if name=='advance_duplicate': pending()
                operation()
                samples=[]
                for _ in range(3):
                    if name=='advance_duplicate': pending()
                    start=time.perf_counter(); operation(); samples.append(time.perf_counter()-start)
                row[name+'_median_seconds']=statistics.median(samples); row['samples'][name]=samples
            pending(); before=len(survey.shared_state()['pending']); survey.advance(manager)
            row['duplicate_entries_removed_per_advance']=before-len(survey.shared_state()['pending'])
            print(json.dumps(row),flush=True); results.append(row)
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps({'python':sys.version,'platform':platform.platform(),'source':str(args.source.resolve()),
            'scope':'Synthetic minimal completed jobs; warm OS caches; three samples per operation; no network or science. Startup reconciliation excluded from hot-path timings. Each duplicate trial resets the same 50-entry pending page. Full list remains an unbounded export-style operation; page50 is the API path.',
            'results':results},indent=2)+'\n')

if __name__=='__main__': main()
