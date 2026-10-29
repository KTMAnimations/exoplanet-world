#!/usr/bin/env python3
"""Run the shipped WASM worker against frozen JPL controls, locally or live.

All source/engine requests are GETs. Observations stay in the isolated browser;
this script never writes a classification or uploads an orbit to any server.
"""
import argparse
import asyncio
import copy
import hashlib
import json
import sys
from pathlib import Path
from urllib.parse import urlparse
from playwright.async_api import async_playwright
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'services/worker'))
from app.asteroids.orbits import solve_with_followup as solve
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--base-url', default='http://127.0.0.1:3112')
parser.add_argument('--output', type=Path, default=ROOT/'output/playwright/asteroid-orbits')
args = parser.parse_args()
args.output.mkdir(parents=True, exist_ok=True)
cases = []
for name in ['ceres', 'vesta', 'pallas', 'eros']:
    spec = json.loads((ROOT/f'services/worker/tests/fixtures/asteroid-orbits/{name}.json').read_text())['specification']
    cases.append({'id': name, 'specification': spec})
    noisy = copy.deepcopy(spec); rng = np.random.default_rng(144)
    for o in noisy['observations']:
        o['ra'] += rng.normal(0, .3)/3600/np.cos(np.deg2rad(o['dec'])); o['dec'] += rng.normal(0, .3)/3600
    cases.append({'id': name+'-noise', 'specification': noisy})
    corrupt = copy.deepcopy(spec)
    for o in corrupt['observations'][-2:]: o['ra'] += 30/3600
    cases.append({'id': name+'-wrong-night', 'specification': corrupt})
short = copy.deepcopy(cases[0]['specification'])
start = short['observations'][0]['mjd_utc']
for i, o in enumerate(short['observations']): o['mjd_utc'] = start+i/1440
cases.append({'id': 'short-arc', 'specification': short})
bad = {**copy.deepcopy(cases[0]['specification']), 'observatory': '500'}
cases.append({'id': 'unsupported-site', 'specification': bad})

linked = copy.deepcopy(cases[0]['specification'])
measurements = linked['observations']
linked['observations'] = measurements[:4]
linked['followup_groups'] = [{'tracks': [{'id': str(i), 'catalog_status': 'unmatched', 'observations': measurements[i:i+2]}]} for i in (4,6)]
cases.append({'id': 'linked-nights', 'specification': linked})
ambiguous = copy.deepcopy(linked)
ambiguous['followup_groups'][0]['tracks'] *= 2
cases.append({'id': 'ambiguous-night-links', 'specification': ambiguous})



async def main():
    native = {case['id']: solve(case['specification']) for case in cases}
    source_hash = hashlib.sha256((ROOT/'services/worker/app/asteroids/orbits.py').read_bytes()).hexdigest()
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless=True)
        context = await browser.new_context()
        requests = []; errors = []
        context.on('request', lambda r: requests.append({'method': r.method, 'url': r.url}))
        page = await context.new_page(); page.on('pageerror', lambda e: errors.append(str(e)))
        url = args.base_url.rstrip('/')+'/local-orbit-test'
        await page.route(url, lambda r: r.fulfill(content_type='text/html', body='<!doctype html><title>Local orbit verification</title>'))
        await page.goto(url)
        output = await page.evaluate('''async cases => {
          const {worker:url} = await (await fetch('/browser/asteroids-bootstrap.json', {cache:'no-store'})).json();
          const worker = new Worker(url), results = [];
          try {
            for (const input of cases) {
              const value = await new Promise((resolve,reject) => {
                const timeout = setTimeout(()=>reject(Error('worker timeout')),180000);
                worker.onerror = event => {clearTimeout(timeout);reject(Error(event.message));};
                worker.onmessage = ({data}) => {
                  if(data.id !== input.id) return;
                  if(data.event === 'result') {clearTimeout(timeout);resolve(data.result);}
                  if(data.event === 'error') {clearTimeout(timeout);reject(Error(data.message));}
                };
                worker.postMessage(input);
              });
              results.push({id:input.id,result:value});
            }
            return {worker:url,results};
          } finally { worker.terminate(); }
        }''', cases)
        parity_tolerances = {'a_au': 1e-6, 'e': 1e-6, 'i_deg': 1e-4, 'node_deg': 1e-4, 'perihelion_deg': 1e-4, 'mean_anomaly_deg': 1e-4, 'period_days': 1e-3}
        (args.output/'raw-results.json').write_text(json.dumps(output, indent=2)+'\n')
        for case in output['results']:
            result = case['result']; reference = native[case['id']]
            assert result['source_sha256'] == source_hash, 'Served science source differs from the checked source'
            assert result['status'] == reference['status'], (case['id'], result, reference)
            if result['elements']:
                for key, value in result['elements'].items():
                    if value is not None: assert abs(value-reference['elements'][key]) < parity_tolerances[key], (case['id'], key, value, reference['elements'][key])
            else: assert reference['elements'] is None
        origin = urlparse(args.base_url).netloc
        assert all(r['method'] == 'GET' and urlparse(r['url']).netloc == origin for r in requests), requests
        assert not errors, errors
        output.update(source_sha256=source_hash, cases=len(cases), native_browser_agreement=True, absolute_parity_tolerances=parity_tolerances, same_origin_get_only=True,
                      scope='Four frozen JPL ephemerides plus noise, wrong-night and invalid-input controls; not real-image precision/recall.')
        (args.output/'report.json').write_text(json.dumps(output, indent=2)+'\n')
        print(json.dumps({k:v for k,v in output.items() if k != 'results'}, indent=2))
        await context.close(); await browser.close()

asyncio.run(main())
