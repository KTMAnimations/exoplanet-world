#!/usr/bin/env python3
"""Benchmark automatic asteroid search: helper slot versus browser, same public fields.

Runs a local copy of the worker's automatic-search API against the live NOIRLab
archive and SkyBoT. The native helper pool searches N fields first; a second,
independent server copy then offers exactly those fields to headless Chrome
running the website's autopilot and Pyodide worker. Reports per-stage timing,
peak memory and whether both runtimes measured the same tracklets.

Requires `npm run build:browser`, Chrome, and Python with the worker
requirements plus playwright, uvicorn and psutil.
"""
import argparse
import asyncio
import json
import re
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import threading
import time
from unittest.mock import Mock
from uuid import uuid4

import httpx
import psutil
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/worker'), str(ROOT / 'services')]
from app.asteroids.api import router  # noqa: E402
from app.asteroids.manager import AsteroidManager  # noqa: E402
from app.rubin.storage import atomic_json, read_json  # noqa: E402
from local_runner.asteroids import AsteroidPool  # noqa: E402
from local_runner.cloud import CloudError  # noqa: E402

CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--fields', type=int, default=3)
parser.add_argument('--work', type=Path, default=ROOT / 'runtime/asteroid-autonomy-benchmark')
parser.add_argument('--output', type=Path, default=ROOT / 'docs/asteroid-autonomy-benchmark.json')
parser.add_argument('--chrome', default=CHROME if Path(CHROME).exists() else '', help="Chrome executable; '' uses Playwright's Chromium")
parser.add_argument('--reuse-native', action='store_true', help='Keep the native results in --work and rerun only the browser')
parser.add_argument('--timeout', type=float, default=3600)
args = parser.parse_args()


def server(manager, owner, port):
    app = FastAPI()
    app.include_router(router(manager, lambda: None))

    @app.api_route('/api/asteroids/{rest:path}', methods=['GET', 'POST'])
    async def website(rest: str, request: Request):
        # The website's proxy: account from the session, runtime from the route.
        body = await request.body()
        if rest.endswith('/claim'): body = json.dumps({'runtime': 'browser'}).encode()
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}', timeout=600) as client:
            reply = await client.request(request.method, f'/asteroids/{owner}/{rest}', content=body or None,
                                         headers={'Content-Type': 'application/json'})
        return Response(reply.content, reply.status_code, media_type=reply.headers.get('content-type'))

    @app.get('/api/browser/runtime/{version}/{file}')
    async def runtime(version: str, file: str, request: Request):
        # As the website serves pinned Pyodide: precompressed, decoded by the browser.
        if version != '0.26.4' or not re.fullmatch(r'[A-Za-z0-9_+.-]{1,200}', file) or file.startswith('.'): return Response(status_code=404)
        for suffix, encoding in (('.br', 'br'), ('.gz', 'gzip')):
            path = ROOT / 'public/browser/pyodide' / version / (file + suffix)
            if path.is_file():
                kind = 'text/javascript' if file.endswith('.js') else 'application/wasm' if file.endswith('.wasm') else 'application/json' if file.endswith('.json') else 'application/octet-stream'
                data = path.read_bytes()
                if encoding not in request.headers.get('accept-encoding', ''):
                    import brotli, gzip
                    return Response(brotli.decompress(data) if encoding == 'br' else gzip.decompress(data), media_type=kind)
                return Response(data, media_type=kind, headers={'Content-Encoding': encoding})
        return Response(status_code=404)

    @app.get('/')
    async def page():
        return Response('<!doctype html><title>Asteroid benchmark</title>', media_type='text/html')
    app.mount('/browser', StaticFiles(directory=ROOT / 'public/browser'))
    instance = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='warning'))
    thread = threading.Thread(target=instance.run, daemon=True); thread.start()
    while not instance.started:
        if not thread.is_alive(): raise SystemExit(f'Port {port} is in use; stop the other benchmark first.')
        time.sleep(.05)
    return instance


def manager(directory):
    m = AsteroidManager(root=directory); m.thread = Mock(); m.thread.is_alive.return_value = True
    return m


class Cloud:
    """The website's device route for one paired computer."""
    def __init__(self, port, owner):
        self.base, self.owner, self.device = f'http://127.0.0.1:{port}', owner, uuid4()
        self.user, self.connection = {'id': owner}, {'token': 'benchmark'}

    def path(self, path):
        parts = path.split('/')  # /api/local/asteroids/slots/<n>/<endpoint>
        return f'{self.base}/asteroids/{self.owner}/auto/device-{self.device}-{parts[5]}/' + '/'.join(parts[6:])

    def request(self, method, path, *, json=None, timeout=600):
        reply = httpx.request(method, self.path(path), json=json, timeout=600)
        if reply.status_code >= 400: raise CloudError(reply.json().get('detail', 'error'), reply.status_code)
        return reply.json()

    def stream(self, path, **_):
        return httpx.stream('GET', self.path(path), timeout=600)


def done(m, owner):
    totals = m.autonomous.summary(owner)['totals']
    return totals['fields'] + totals['failed']


class Peak:
    """Peak resident memory of matching descendant processes, sampled every 0.2 s."""
    def __init__(self, match):
        self.match, self.value, self.stop = match, 0, threading.Event()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        me = psutil.Process()
        while not self.stop.wait(.2):
            total = 0
            for child in me.children(recursive=True):
                try:
                    if self.match(child): total += child.memory_info().rss
                except psutil.Error: pass
            self.value = max(self.value, total)


def entries(m, owner):
    out = []
    for key, entry in read_json(m.directory(owner) / 'autonomous.json')['contributors'].items():
        for job in entry['jobs']:
            out += (read_json(m.directory(owner, job) / 'autonomous-log.json', {}) or {}).get('entries', [])
    return {json.dumps(e['search'], sort_keys=True): e for e in out if e.get('search')}


def native_phase(directory, port):
    m = manager(directory); owner = str(uuid4())
    atomic_json(m.directory(owner) / 'measurer.json', {'name': 'Benchmark', 'observer_code': 'BENCH', 'consent_at': 'now'})
    instance = server(m, owner, port)
    pool = AsteroidPool(Cloud(port, owner), directory / 'helper')
    peak = Peak(lambda p: 'asteroids_worker' in ' '.join(p.cmdline()))
    started = time.monotonic()
    pool.configure(enabled=True, workers=1)
    deadline = time.monotonic() + args.timeout
    while done(m, owner) < args.fields and time.monotonic() < deadline: time.sleep(1)
    wall = time.monotonic() - started
    pool.configure(enabled=False); pool.stop(); peak.stop.set(); instance.should_exit = True
    return m, owner, entries(m, owner), {'wall_seconds': wall, 'peak_rss_bytes': peak.value}


def offer_same_fields(source, target, searched):
    """A fresh server copy where only the fields the helper searched are available."""
    shared = target / '_shared'; shared.mkdir(parents=True)
    state = read_json(source / '_shared' / 'registry.json')
    for key, field in state['fields'].items():
        wanted = json.dumps(field['search'], sort_keys=True) in searched
        field['attempts'] = 0
        for name in ('complete', 'lease', 'automatic', 'field_failures', 'unusable', 'retry_after', 'reservations'):
            field.pop(name, None)
        if not wanted: field['retry_after'] = time.time() + 10 * 86400
    assert sum(json.dumps(f['search'], sort_keys=True) in searched for f in state['fields'].values()) == len(searched)
    state['candidates'] = {}
    atomic_json(shared / 'registry.json', state)
    if (source / '_shared' / 'planning').exists(): shutil.copytree(source / '_shared' / 'planning', shared / 'planning')


async def browser_phase(directory, port):
    m = manager(directory); owner = str(uuid4())
    atomic_json(m.directory(owner) / 'measurer.json', {'name': 'Benchmark', 'observer_code': 'BENCH', 'consent_at': 'now'})
    instance = server(m, owner, port)
    bundle = subprocess.run(['npx', 'esbuild', 'src/lib/asteroid-autopilot.ts', '--bundle', '--format=iife', '--global-name=Autopilot'],
                            cwd=ROOT, capture_output=True, text=True, check=True).stdout
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=args.chrome or None, headless=True)
        peak = Peak(lambda proc: 'Chrome' in proc.name() or 'chrome' in proc.name())
        page = await browser.new_page()
        await page.goto(f'http://127.0.0.1:{port}/')
        await page.add_script_tag(content=bundle)
        started = time.monotonic()
        await page.evaluate('() => { window.states = []; window.pilot = new Autopilot.AsteroidAutopilot(s => window.states.push(s)); return window.pilot.start(); }')
        deadline = time.monotonic() + args.timeout
        while done(m, owner) < args.fields and time.monotonic() < deadline:
            if not await page.evaluate('() => window.pilot.running'): break
            await asyncio.sleep(1)
        wall = time.monotonic() - started
        errors = await page.evaluate('() => window.states.filter(s => s.error).map(s => s.error).slice(-5)')
        await page.evaluate('() => window.pilot.stop()')
        peak.stop.set(); await browser.close()
    instance.should_exit = True
    return entries(m, owner), {'wall_seconds': wall, 'peak_rss_bytes': peak.value, 'errors': errors}


def stage(rows, name):
    values = [r['timing'][name] for r in rows if (r.get('timing') or {}).get(name) is not None]
    return round(statistics.median(values), 2) if values else None


def main():
    if args.reuse_native:
        m = manager(args.work / 'native')
        owner = next(p.name for p in (args.work / 'native').iterdir() if (p / 'autonomous.json').exists())
        native, native_run = entries(m, owner), read_json(args.work / 'native-run.json')
        shutil.rmtree(args.work / 'browser', ignore_errors=True)
    else:
        shutil.rmtree(args.work, ignore_errors=True); args.work.mkdir(parents=True)
        print(f'Native helper: searching {args.fields} public fields…', flush=True)
        _, _, native, native_run = native_phase(args.work / 'native', 8931)
        atomic_json(args.work / 'native-run.json', native_run)
    offer_same_fields(args.work / 'native', args.work / 'browser', native)
    print('Browser: same fields in headless Chrome…', flush=True)
    browser, browser_run = asyncio.run(browser_phase(args.work / 'browser', 8932))
    fields, parity = [], True
    for key, n in native.items():
        b = browser.get(key)
        same = bool(b) and n['state'] == b['state'] and n.get('detections') == b.get('detections') and n.get('tracks') == b.get('tracks')
        parity &= same
        fields.append({'search': n['search'], 'same_result': same,
                       **{name: {k: e.get(k) for k in ('state', 'detections', 'tracks', 'reason', 'timing')} for name, e in (('native', n), ('browser', b or {}))}})
    report = {'measured_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'fields': len(fields), 'identical_results': parity,
              'machine': {'cpu_count': psutil.cpu_count(), 'memory_bytes': psutil.virtual_memory().total, 'platform': sys.platform},
              'runtimes': {name: {**run, **{f'median_{s}': stage(list(rows.values()), s) for s in ('seconds', 'startup_seconds', 'download_seconds', 'analysis_seconds', 'catalog_seconds')}}
                           for name, rows, run in (('native', native, native_run), ('browser', browser, browser_run))},
              'per_field': fields}
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report['runtimes'], indent=2), f'\nIdentical results: {parity}', flush=True)


if __name__ == '__main__':
    main()
