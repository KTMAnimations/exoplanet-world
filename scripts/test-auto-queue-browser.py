"""Run the auto queue in real Chromium with real WASM and a synthetic account.

Account, observation and solver endpoints are mocked; no production data is changed.
Public catalogue lookups go to their real services through a stand-in for the relay.
--fixture points to an inspector fixture with fixture.zip and review.json.
"""
import argparse
import asyncio, hashlib, io, json, re, time, urllib.parse, urllib.request, zipfile
from pathlib import Path
from astropy.io import fits
from astropy.wcs import WCS
from playwright.async_api import async_playwright, expect

parser = argparse.ArgumentParser()
parser.add_argument('--fixture', type=Path, required=True)
parser.add_argument('--origin', default='http://127.0.0.1:3192')
parser.add_argument('--output', type=Path, default=Path('output/playwright/auto-queue'))
parser.add_argument('--filter', default='Johnson V', help='FITS FILTER to write into the frames; the fixture\'s own V is not an EXOTIC filter name, so with an empty value every observation stops for review')
parser.add_argument('--no-solve', action='store_true', help='Leave plate solving unavailable, so every observation needs review')
parser.add_argument('--minutes', type=float, default=25)
args = parser.parse_args()
args.output.mkdir(parents=True, exist_ok=True)
origin = args.origin.rstrip('/')
review = json.loads((args.fixture / 'review.json').read_text())
user = dict(id='00000000-0000-4000-8000-000000000777', email='test@example.test', displayName='J Doe', observerCode='TEST', aavsoProfile={})
jobs, errors, unexpected, solves, started = {}, [], [], [], []

# WASP-12 sits on the fixture's target star, so the catalogue places the target there.
wcs = WCS(naxis=2); wcs.wcs.crpix = [43., 43.]; wcs.wcs.cdelt = [-1.1 / 3600, 1.1 / 3600]; wcs.wcs.crval = [97.636645, 29.672266]; wcs.wcs.ctype = ['RA---TAN', 'DEC--TAN']
wcs_header = wcs.to_header().tostring()

def relay(url, method, body):
    request = urllib.request.Request(url, data=body.encode() if body else None, method=method,
        headers={'Accept': '*/*', 'User-Agent': 'catalogue-test', **({'Content-Type': 'application/x-www-form-urlencoded'} if body else {})})
    with urllib.request.urlopen(request, timeout=60) as response: return response.read()

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
        context = await browser.new_context(viewport={'width': 1440, 'height': 1000})
        page = await context.new_page()
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('console', lambda message: message.type == 'error' and print('CONSOLE:', message.text[:300], flush=True))

        async def handle(route):
            request = route.request
            address = urllib.parse.urlparse(request.url)
            path, query = address.path, urllib.parse.parse_qs(address.query)
            async def reply(value, status=200): await route.fulfill(status=status, content_type='application/json', body=json.dumps(value))
            if '/api/browser/runtime/' in path or path == '/api/planet-identity': return await route.continue_()
            if path == '/api/auth/session': return await reply({'user': user})
            if path == '/api/gallery': return await reply({'contributions': []})
            if path in ('/api/activity', '/api/aavso/connection', '/api/eclipsing-binary'): return await reply({})
            if path.startswith(('/api/microobservatory', '/api/lco', '/api/liverpool', '/api/finder-chart')): return await reply({'error': 'Not available in this test'}, 503)
            if path == '/api/account/astrometry': return await reply({'configured': False})
            if path == '/api/jobs': return await reply({'jobs': list(jobs.values())})
            if path == '/api/admin-token':
                return await reply({'unlocked': True}) if request.post_data_json.get('token') == 'admintoken' else await reply({'error': 'Admin token not accepted.'}, 403)
            if path == '/api/browser/session': return await reply({})
            if path == '/api/browser/jobs':
                body = request.post_data_json
                jobs[body['jobId']] = {**jobs.get(body['jobId'], dict(id=body['jobId'], sourceName=body.get('sourceName', 'fixture.zip'), sourceSize=body.get('sourceSize', 0), state='queued', progress=1,
                    message='Opening', target=None, createdAt='2026-12-17T12:00:00Z', updatedAt='2026-12-17T12:00:00Z', artifacts=[], quality=None, submission=None, error=None)),
                    'execution': dict(kind='local', runtime='browser', deviceId='test', deviceName='This browser', attempt=body.get('attempt'), phase='computing', sequence=0, lastSeenAt='2026-12-17T12:00:00Z', port=0)}
                return await reply({'job': jobs[body['jobId']]})
            match = re.fullmatch(r'/api/browser/jobs/([^/]+)/(status|solve|results)', path)
            if match:
                jobid, action = match.groups()
                if action == 'status':
                    jobs[jobid] = {**jobs.get(jobid, {'id': jobid}), **request.post_data_json}
                    return await reply({'accepted': True})
                if action == 'solve':
                    solve = json.loads(query['context'][0]); solves.append(request.method)
                    if args.no_solve: return await reply({'error': 'Plate solving is unavailable in this test'}, 503)
                    return await reply(dict(state='succeeded', reference_file=solve['reference_file'], frame_review_revision=solve['revision'], planet_name=solve['planet_name'], width=128, height=128,
                        calibrated=bool(solve.get('calibrated')), geometry_preserved=True, solver='local-astrometry.net', wcs_header=wcs_header, wcs_sha256=hashlib.sha256(wcs_header.encode()).hexdigest()))
                return await reply({'job': jobs.get(jobid, {'id': jobid})})
            if path == '/api/browser/catalog':
                try: return await route.fulfill(status=200, content_type='application/octet-stream', body=await asyncio.to_thread(relay, query['url'][0], request.method, request.post_data))
                except Exception as error: print('CATALOGUE:', query['url'][0][:120], error, flush=True); return await route.fulfill(status=502, body='Catalogue or model download failed')
            if path == '/api/published-transit': return await reply({'events': [], 'source': 'test', 'paired': None})
            if path == '/api/planet-transit-window': return await reply({'planet': None, 'reason': 'Published transit predictions could not be checked. Choose the observed planet.', 'candidates': []}, 503)
            match = re.fullmatch(r'/api/jobs/([^/]+)(/.*)?', path)
            if match:
                jobid, rest = match.groups()
                if not rest: return await reply({'job': jobs[jobid]}) if jobid in jobs else await reply({'error': 'Observation not found'}, 404)
                if rest == '/inputs': return await reply({'expired': False, 'restore': 'upload', 'expires_at': None})
                if rest.startswith('/artifacts/'): return await reply({'error': 'Not saved to the account in this test'}, 404)
            unexpected.append(f'{request.method} {path}')
            return await reply({'error': 'Unexpected test request: ' + path}, 404)
        await context.route('**/api/**', handle)

        async def rows():
            return await page.locator('.auto-queue-item').evaluate_all("items => items.map(item => item.innerText.replace(/\\s+/g, ' ').trim())")
        try:
            await page.goto(f'{origin}/settings')
            await page.get_by_label('Admin token', exact=True).wait_for(timeout=120000)
            assert not await page.get_by_role('checkbox', name='Queue new datasets', exact=False).count()
            await page.get_by_label('Admin token', exact=True).fill('wrong')
            await page.get_by_role('button', name='Unlock', exact=True).click()
            await page.get_by_text('Admin token not accepted.', exact=True).wait_for()
            await page.get_by_label('Admin token', exact=True).fill('admintoken')
            await page.get_by_role('button', name='Unlock', exact=True).click()
            toggle = page.get_by_role('checkbox', name='Queue new datasets', exact=False)
            await toggle.wait_for()
            assert not await toggle.is_checked(), 'auto mode must start off'
            await page.screenshot(path=str(args.output / 'settings-unlocked.png'))
            await toggle.check()
            print('Settings: wrong token refused, admintoken unlocks, auto mode starts off: PASS', flush=True)

            await page.goto(f'{origin}/observations/new')
            await page.get_by_text('Auto mode is on.', exact=False).wait_for(timeout=120000)
            await page.get_by_role('button', name='I have a ZIP or report', exact=True).click()
            picker = page.locator('input[type=file]').first
            assert await picker.get_attribute('multiple') is not None
            archive = (args.fixture / 'fixture.zip').read_bytes()
            if args.filter:
                output = io.BytesIO()
                with zipfile.ZipFile(io.BytesIO(archive)) as source, zipfile.ZipFile(output, 'w', zipfile.ZIP_STORED) as target:
                    for entry in source.infolist():
                        data = source.read(entry)
                        if entry.filename.lower().endswith(('.fits', '.fit')):
                            with fits.open(io.BytesIO(data)) as hdus:
                                hdus[0].header['FILTER'] = args.filter
                                buffer = io.BytesIO(); hdus.writeto(buffer); data = buffer.getvalue()
                        target.writestr(entry, data)
                archive = output.getvalue()
            await picker.set_input_files([dict(name=f'night-{index}.zip', mimeType='application/zip', buffer=archive) for index in (1, 2)])
            await page.locator('.auto-queue-item').nth(1).wait_for(timeout=120000)
            assert page.url == f'{origin}/observations/new', page.url
            print('Two ZIPs queued from the upload page without opening either:', await rows(), flush=True)
            await page.screenshot(path=str(args.output / 'queued.png'), full_page=True)

            seen, deadline, shot = [], time.time() + args.minutes * 60, False
            while time.time() < deadline:
                current = await rows()
                if current != (seen[-1] if seen else None): seen.append(current); print(time.strftime('%H:%M:%S'), current, flush=True)
                if not shot and any(row.startswith('Running') for row in current) and any(row.startswith('Waiting') for row in current):
                    shot = True; await page.screenshot(path=str(args.output / 'running.png'), full_page=True)
                if len(current) == 2 and not any(row.startswith(('Running', 'Waiting')) for row in current): break
                await asyncio.sleep(1)
            final = await rows()
            await page.screenshot(path=str(args.output / 'finished.png'), full_page=True)
            assert len(final) == 2 and not any(row.startswith(('Running', 'Waiting')) for row in final), final
            assert not any(sum(row.startswith('Running') for row in snapshot) > 1 for snapshot in seen), 'two observations ran at once'
            print('Queue settled:', final, flush=True)
            print('Summary:', await page.locator('.auto-queue header p').inner_text(), flush=True)
            states = {key: job.get('state') for key, job in jobs.items()}
            print('Observation states reported to the account:', states, 'solver calls:', len(solves), flush=True)

            await page.locator('.auto-queue-item a').first.click()
            await page.wait_for_url(re.compile(r'/observations/[0-9a-f-]{36}'))
            await page.locator('main h1, main h2').first.wait_for(timeout=180000)
            await asyncio.sleep(20)
            print('Opened from the queue:', [text.strip() for text in await page.locator('main h1, main h2').all_inner_texts()][:4], flush=True)
            await page.screenshot(path=str(args.output / 'opened.png'), full_page=True)
            if any(row.startswith('Needs review') for row in final[:1]):
                # A person opening it finds the review as auto mode left it.
                if not await page.get_by_role('heading', name='Choose your stars', exact=True).count():
                    await page.get_by_role('button', name='Continue to star selection', exact=False).click()
                await page.get_by_role('heading', name='Choose your stars', exact=True).wait_for()
                target = page.get_by_role('group', name='Target star', exact=True)
                picked = [await target.get_by_label(axis, exact=True).input_value() for axis in ('X', 'Y')]
                comparisons = await page.get_by_role('list', name='Selected comparison stars', exact=True).get_by_role('listitem').all_inner_texts()
                print('Kept for the person: target', picked, 'comparison stars', [text.replace('\n', ' ') for text in comparisons], flush=True)
                await page.screenshot(path=str(args.output / 'opened-stars.png'), full_page=True)
                assert all(picked) and comparisons, (picked, comparisons)
            assert not await page.get_by_text('Submitted to AAVSO', exact=False).count()
            assert not unexpected, unexpected
            assert not errors, errors
            print('PASS', flush=True)
        except BaseException:
            print('ROWS:', await rows(), flush=True)
            print('UNEXPECTED:', unexpected, flush=True); print('ERRORS:', errors, flush=True)
            print('PAGE:', (await page.locator('body').inner_text())[:3000], flush=True)
            await page.screenshot(path=str(args.output / 'failure.png'), full_page=True)
            raise
        finally: await browser.close()
asyncio.run(main())
