#!/usr/bin/env python3
"""Grade actual Chromium submissions from the isolated public-TESS fixture."""
import argparse
import json
from pathlib import Path
from uuid import UUID
from unittest.mock import patch
import numpy as np
from app.discovery import science, search_cache
from app.discovery.contribution_science import checksum, load_inputs, regenerate

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--runtime',type=Path,required=True)
parser.add_argument('--browser-report',type=Path,required=True)
parser.add_argument('--output',type=Path,required=True)
args=parser.parse_args()
runtime=args.runtime.resolve()
if not any(p.parent==Path('/tmp').resolve() and p.name.startswith(('exoplanet-discovery-fixture-','exoplanet-discovery-benchmark-')) for p in (runtime,*runtime.parents)):
    parser.error('Use an owned temporary integration fixture, never application data.')
browser=json.loads(args.browser_report.read_text())['real_quorum']
assert browser['every_case_paired'] and browser['independent_contexts']==2
report=[]
for identifier in browser['jobs']:
    directory=runtime/'discovery/shared/jobs'/str(UUID(identifier))
    job=json.loads((directory/'job.json').read_text())
    assert job.get('browser_proposal') and job.get('browser_submitted_count')==2
    assert len(set(job['contribution_peers']))==2
    assert checksum(directory/'browser-inputs.npz')==job['browser_inputs']['sha256']
    curves,metadata=load_inputs(directory/'browser-inputs.npz')
    proposals=json.loads((directory/'browser-proposals.json').read_text())
    actual,verification=regenerate(curves,metadata,[p['trace'] for p in proposals],
                                  audit=job.get('browser_audit',False),seed=job['browser_challenge_seed'])
    with patch.object(search_cache,'cached_enhanced_search',lambda c,k,o,p,compute:compute(c,k,o,p)):
        expected=science.search(curves,metadata['known'],metadata['options'],lambda *_:None)
    assert actual['candidates']==expected['candidates'],identifier
    np.testing.assert_array_equal(actual['csv_data'],expected['csv_data'])
    assert actual['lane_data'].keys()==expected['lane_data'].keys()
    for lane in expected['lane_data']:
        np.testing.assert_array_equal(actual['lane_data'][lane]['rows'],expected['lane_data'][lane]['rows'])
    record={'job':identifier,'tic':metadata['target'],'input_sha256':job['browser_inputs']['sha256'],
            'products':[curve['metadata'] for curve in curves],'independent_browser_submissions':2,
            'candidate_measurements_bitwise_identical':True,'canonical_cadences_bitwise_identical':True,
            'verification':verification}
    report.append(record)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2,allow_nan=False)+'\n')
    print(json.dumps({'tic':metadata['target'],'state':'passed','full_native_audit':verification['full_native_audit']}),flush=True)
assert len(report)==len(browser['jobs'])>0
