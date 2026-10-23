#!/usr/bin/env python3
"""Frozen background controls; absence from TOI is not a normal-star label.

Sampling is by TIC hash before loading flux, stratified by sector and pipeline
within explicitly bounded archive inventory pages. Adjudicated FP/FA signals in
TOI remain the labelled-negative cohort; this cohort measures background alerts.
"""
from __future__ import annotations
import argparse
from collections import defaultdict
from functools import partial
import importlib.util
import json
import multiprocessing
from pathlib import Path
import sys

spec = importlib.util.spec_from_file_location('catalog_benchmark', Path(__file__).with_name('benchmark-discovery-catalog.py'))
bench = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = bench
spec.loader.exec_module(bench)
SECTORS = [9, 37, 61, 87, 98]
QUOTA = 200


def prepare(root):
    from app.discovery import archive
    roster = bench.roster(root)
    excluded = {host['tic'] for host in roster}
    chosen, inventories, shortages = {}, [], []
    for sector in SECTORS:
        for source in archive.SOURCES:
            cache = root / 'control-inventories' / f'{sector}-{source}.json'
            if cache.exists():
                payload = json.loads(cache.read_text())
            else:
                payload = archive.observations(sector=sector, source=source, page=1, size=10000)
                bench.write(cache, payload)
            grouped = defaultdict(list)
            for row in payload['data']:
                if archive.valid_light_curve(row):
                    tic = str(int(row['target_name']))
                    if tic not in excluded and tic not in chosen:
                        grouped[tic].append(row)
            order = sorted(grouped, key=lambda tic:bench.digest((bench.SEED + ':controls:' + tic).encode()))
            selected = order[:QUOTA]
            for tic in selected:
                chosen[tic] = {'tic':tic,'partition':bench.partition(tic),'references':[],
                    'control_scope':'TOI-unreported background control; not a certified non-planet',
                    'selected_sectors':[sector],'available_sectors':[sector],'omitted_sectors':[],
                    'products':archive.select_manifest_products(grouped[tic],tic,[sector],source),'star':{}}
            inventories.append({'file':cache.name,'sha256':bench.digest(cache.read_bytes()),'sector':sector,
                'source':source,'page':1,'page_size':10000,'returned':len(payload['data']),'selected':len(selected)})
            if len(selected) < QUOTA: shortages.append({'sector':sector,'source':source,'missing':QUOTA-len(selected)})
            print('Control stratum',sector,source,len(selected),'total',len(chosen),flush=True)
    hosts = list(chosen.values())
    for start in range(0,len(hosts),100):
        group = hosts[start:start+100]
        try: stars = archive.star_details([host['tic'] for host in group])
        except archive.ArchiveError: stars = {}
        for host in group:host['star'] = stars.get(host['tic'],{})
    bench.write(root/'control-cohort-manifest.json',{'schema':1,'seed':bench.SEED,'hosts':hosts,'inventories':inventories,
        'shortages':shortages,'exclusion':'Every TIC in the frozen NASA TOI roster',
        'scope':'First bounded archive page in each declared sector/pipeline; hash selection before inspecting any flux. Not representative of the complete archive. No true-negative claim. Single-sector background alert experiment.'})
    return hosts


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--workers',type=int,default=1)
    parser.add_argument('--name',default='controls-baseline')
    parser.add_argument('--prepare-only',action='store_true')
    args=parser.parse_args()
    bench.initialize(args.source,args.root,args.name)
    manifest=args.root/'control-cohort-manifest.json'
    hosts=json.loads(manifest.read_text())['hosts'] if manifest.exists() else prepare(args.root)
    descriptor={'schema':1,'cohort_sha256':bench.digest(manifest.read_bytes()),'harness_sha256':bench.digest(Path(__file__).read_bytes()),
        'catalog_harness_sha256':bench.digest(Path(bench.__file__).read_bytes()),'search':bench.SEARCH,
        'source_files':{p.name:bench.digest(p.read_bytes()) for p in sorted((args.source/'services/worker/app/discovery').glob('*.py'))}}
    settings=args.root/(args.name+'-settings.json')
    if settings.exists() and json.loads(settings.read_text())!=descriptor:raise ValueError('Existing experiment has different settings.')
    bench.write(settings,descriptor)
    if args.prepare_only:return
    path=args.root/(args.name+'.jsonl')
    done={json.loads(line)['tic'] for line in path.read_text().splitlines()} if path.exists() else set()
    with multiprocessing.get_context('spawn').Pool(processes=args.workers,initializer=bench.initialize,
            initargs=(args.source,args.root,args.name),maxtasksperchild=8) as pool,path.open('a') as output:
        for record in pool.imap_unordered(partial(bench.run_host,root=args.root),[host for host in hosts if host['tic'] not in done],chunksize=1):
            output.write(json.dumps(record,allow_nan=False)+'\n');output.flush()
            print(record['tic'],record['state'],round(record['seconds'],2),flush=True)


if __name__=='__main__':main()
