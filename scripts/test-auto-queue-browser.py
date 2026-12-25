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
parser.add_argument('--account', action='store_true', help='Instead of uploading, start with an archive import the account is still downloading')
parser.add_argument('--no-solve', action='store_true', help='Leave plate solving unavailable, so every observation needs review')
parser.add_argument('--picks', type=int, default=0, help='Instead of uploading, hold this many archive datasets picked for the queue and check they are imported a few at a time')
parser.add_argument('--reload', action='store_true', help='Reload the page while the first observation is being inspected and again while EXOTIC runs')
parser.add_argument('--watch', action='store_true', help='Open the observation auto mode is working on and watch its review page take the steps')
parser.add_argument('--lanes', type=int, default=1, help='How many observations the queue may work on at once; 0 leaves it to the computer\'s cores and memory')
parser.add_argument('--nights', type=int, default=2, help='How many ZIPs to upload')
parser.add_argument('--minutes', type=float, default=25)
args = parser.parse_args()
args.output.mkdir(parents=True, exist_ok=True)
origin = args.origin.rstrip('/')
review = json.loads((args.fixture / 'review.json').read_text())
user = dict(id='00000000-0000-4000-8000-000000000777', email='test@example.test', displayName='J Doe', observerCode='TEST', aavsoProfile={})
jobs, errors, unexpected, solves, started = {}, [], [], [], []
reviewers = {}
imported = '77777777-7777-4777-8777-777777777777'
download = dict(until=None, refused=0)
posts = dict(count=0, open=0, overlapped=False, refuse=1, bodies=[])
problems = []
def account_job():
    done = download['until'] is not None and time.time() >= download['until']
    return dict(id=imported, sourceName='Liverpool-WASP-12-2024-11-27.zip', sourceSize=(args.fixture / 'fixture.zip').stat().st_size, target='WASP-12 b' if done else None, frameCount=45 if done else None,
        state='ready' if done else 'queued', progress=18 if done else 2, message='Ready for review' if done else 'Waiting for FITS inspection', telescope='Synthetic test' if done else None,
        createdAt='2026-12-17T12:00:00Z', updatedAt='2026-12-17T12:00:00Z', artifacts=[], quality=None, submission=None, error=None, execution=None)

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
        if args.lanes: await context.add_init_script(f"try {{ localStorage.setItem('exoplanet-world:auto-lanes', '{args.lanes}'); }} catch {{}}")
        page = await context.new_page()
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('console', lambda message: message.type == 'error' and print('CONSOLE:', message.text[:300], flush=True))

        retried = []
        deletions = {'open': 0, 'most': 0, 'asked': []}

        async def handle(route):
            request = route.request
            address = urllib.parse.urlparse(request.url)
            path, query = address.path, urllib.parse.parse_qs(address.query)
            async def reply(value, status=200): await route.fulfill(status=status, content_type='application/json', body=json.dumps(value))
            if '/api/browser/runtime/' in path or path == '/api/planet-identity': return await route.continue_()
            if path == '/api/auth/session': return await reply({'user': user})
            # The watchdog checks that the site answers and which release it runs.
            if path == '/api/health': return await reply({'service': 'exoplanet-world-web', 'status': 'ok', 'build': None})
            if path == '/api/gallery': return await reply({'contributions': []})
            if path in ('/api/activity', '/api/aavso/connection', '/api/eclipsing-binary'): return await reply({})
            if path == '/api/browser/problems':
                # A run cut off by a reload reports itself; that is expected here.
                problems.append({key: request.post_data_json.get(key) for key in ('kind', 'message', 'jobId')}); return await reply({})
            if args.picks and path == '/api/microobservatory' and request.method == 'POST':
                # The server's side of an import: no room the first time, then an observation the account starts downloading.
                posts['overlapped'] = posts['overlapped'] or posts['open'] > 0
                posts['open'] += 1; posts['count'] += 1; posts['bodies'].append(request.post_data_json)
                await asyncio.sleep(1)
                posts['open'] -= 1
                if posts['refuse']:
                    posts['refuse'] -= 1
                    return await route.fulfill(status=409, body='The worker queue is full. Try importing in a moment.')
                run = request.post_data_json['runId']
                jobid = f'88888888-8888-4888-8888-{int(run.split("-")[1]):012d}'
                jobs[jobid] = dict(id=jobid, sourceName=f'MicroObservatory-{run}.zip', sourceSize=0, state='queued', progress=3, message='Downloading frames', target=f'Night {run}',
                    createdAt='2026-12-17T12:00:00Z', updatedAt='2026-12-17T12:00:00Z', artifacts=[], quality=None, submission=None, error=None)
                return await reply({'job': jobs[jobid]}, 202)
            if path.startswith(('/api/microobservatory', '/api/lco', '/api/liverpool', '/api/finder-chart')): return await reply({'error': 'Not available in this test'}, 503)
            if path == '/api/account/astrometry': return await reply({'configured': False})
            if args.account and imported not in jobs and (path == '/api/jobs' or path.startswith(f'/api/jobs/{imported}')):
                # The account's own copy, until this browser registers the observation as its own.
                job = account_job()
                if path == '/api/jobs': return await reply({'jobs': [job]})
                rest = path[len(f'/api/jobs/{imported}'):]
                if not rest: return await reply({'job': job})
                if rest == '/inputs': return await reply({'expired': False, 'restore': 'archive', 'expires_at': None})
                if job['state'] != 'ready':
                    download['refused'] += 1
                    return await route.fulfill(status=409, body='Only an observation waiting for review can move to this browser.')
                if rest == '/browser-source':
                    data = (args.fixture / 'fixture.zip').read_bytes()
                    return await route.fulfill(body=data, headers={'Content-Type': 'application/zip', 'Content-Length': str(len(data)), 'X-Observation-Name': job['sourceName'],
                        'X-Observation-Target': 'WASP-12 b', 'X-Browser-Source-Receipt': 'synthetic-transfer-proof'})
                if rest == '/review': return await reply(review)
                if rest == '/execution':
                    solution = dict(state='succeeded', reference_file=review['frames'][0]['path'], frame_review_revision=review['revision'], planet_name='WASP-12 b', width=128, height=128, calibrated=False,
                        geometry_preserved=True, solver='local-astrometry.net', wcs_header=wcs_header, wcs_sha256=hashlib.sha256(wcs_header.encode()).hexdigest())
                    return await reply(dict(busy=False, source_available=True, workspace=dict(version=1, revision=review['revision'], excluded_frames=review.get('excluded_frames', []), solutions=[solution],
                        frames=[{key: frame.get(key) for key in ['path', 'width', 'height', 'observed_at']} for frame in review['frames']])))
            if path == '/api/jobs': return await reply({'jobs': list(jobs.values())})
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
                if not rest and request.method == 'DELETE' and jobid in jobs:
                    # The account takes a while over each deletion; the page must not wait for it.
                    deletions['open'] += 1; deletions['most'] = max(deletions['most'], deletions['open']); deletions['asked'].append(jobid)
                    await asyncio.sleep(6)
                    deletions['open'] -= 1
                    jobs.pop(jobid, None)
                    return await reply({'removed': True})
                if not rest: return await reply({'job': jobs[jobid]}) if jobid in jobs else await reply({'error': 'Observation not found'}, 404)
                if rest == '/inputs': return await reply({'expired': False, 'restore': 'upload', 'expires_at': None})
                if rest == '/retry' and request.method == 'POST' and jobs.get(jobid, {}).get('state') == 'failed':
                    retried.append(jobid)
                    await asyncio.sleep(10)
                    jobs[jobid].update(state='queued', progress=3, message='Queued for inspection', error=None)
                    return await reply({'job': jobs[jobid]})
                if rest.startswith('/artifacts/'): return await reply({'error': 'Not saved to the account in this test'}, 404)
                # A finished observation the account has reported as done is shown from the account, which has no fit to compare here.
                if rest == '/transit-model': return await reply(dict(radiusRatio=None, scaledAxis=None, inclination=None, nasa=None, result=None, nasaError=None))
                if rest == '/reviewed-by' and request.method == 'POST':
                    reviewers[jobid] = json.loads(request.post_data or '{}').get('by')
                    return await reply({'ok': True})
            unexpected.append(f'{request.method} {path}')
            return await reply({'error': 'Unexpected test request: ' + path}, 404)
        await context.route('**/api/**', handle)

        async def rows():
            return await page.locator('.observation-row').evaluate_all("items => items.map(item => item.innerText.replace(/\\s+/g, ' ').trim())")
        queued = lambda row: 'In the auto queue' in row
        running = lambda row: 'Auto mode:' in row
        try:
            await page.goto(f'{origin}/observations')
            toggle = page.get_by_role('switch', name='Auto mode', exact=True)
            await toggle.wait_for(timeout=120000)
            assert await toggle.is_checked(), 'auto mode must start on'
            await page.screenshot(path=str(args.output / 'auto-mode-switch.png'))
            print('Observations: the auto mode switch starts on: PASS', flush=True)

            if args.picks:
                picked = [dict(key=f'microobservatory:run-{index}', provider='microobservatory', runId=f'run-{index}', name=f'Night run-{index}', addedAt=index, state='waiting', night='2026-12-01', frames=40) for index in range(args.picks)]
                await page.evaluate("([key, value]) => localStorage.setItem(key, value)", [f"exoplanet-world:auto-imports:{user['id']}", json.dumps(picked)])
                await page.goto(f'{origin}/observations')
                line = page.locator('.auto-banner')
                await line.wait_for(timeout=120000)
                print('Picked:', await line.inner_text(), flush=True)
                # Every queued dataset is a row in Observations, imported or not.
                await page.wait_for_function("count => document.querySelectorAll('.observation-row').length === count", arg=args.picks, timeout=120000)
                # Refused once for lack of room, then three imported, and no more while those three are unrun.
                await page.wait_for_function("() => document.querySelectorAll('a.observation-row').length === 3", timeout=120000)
                await asyncio.sleep(40)
                text, listed = await line.inner_text(), await rows()
                print('Holding:', text, 'import requests:', posts['count'], 'rows:', len(listed), flush=True)
                assert posts['count'] == 4 and f'{args.picks} waiting' in text and 'to import' not in text, (posts, text)
                assert len(listed) == args.picks and await page.locator('a.observation-row').count() == 3 and await page.locator('.observation-row--pick').count() == args.picks - 3, listed
                assert all('QUEUED' in row and 'In the auto queue' in row for row in listed), listed
                await page.screenshot(path=str(args.output / 'picks.png'), full_page=True)
                # A pending row can be taken out of the queue from the list.
                await page.get_by_role('button', name=f'Remove Night run-{args.picks - 1}, 2026-12-01, from the queue', exact=True).click()
                await page.wait_for_function("count => document.querySelectorAll('.observation-row--pick').length === count", arg=args.picks - 4, timeout=30000)
                # Two imports fail because of their data: they leave the queue as bad data, and two more are imported in their place.
                for jobid in list(jobs)[:2]: jobs[jobid].update(state='failed', error='At least five frames are needed for a reduction.', message='Import failed')
                await page.wait_for_function("() => /2 bad data/.test(document.querySelector('.auto-banner')?.innerText ?? '')", timeout=120000)
                await page.wait_for_function("() => document.querySelectorAll('a.observation-row').length === 5", timeout=120000)
                await asyncio.sleep(15)
                text, listed = await line.inner_text(), await rows()
                print('After two left the queue:', text, 'import requests:', posts['count'], flush=True)
                assert posts['count'] == 6 and f'{args.picks - 3} waiting' in text, (posts, text)
                assert sum('BAD DATA' in row and 'Too few frames' in row for row in listed) == 2, listed
                assert not posts['overlapped'], 'two import requests were open at once'
                assert [body['runId'] for body in posts['bodies']] == ['run-0', 'run-0', 'run-1', 'run-2', 'run-3', 'run-4'], posts['bodies']
                assert all(body.get('confirmImport') is False for body in posts['bodies'])
                await page.screenshot(path=str(args.output / 'picks-after.png'), full_page=True)
                # An import that failed for a reason other than its data, and was given up on, stays failed until
                # "Try failed again" is pressed. Bad data is left as it is.
                stuck = [list(jobs)[2], list(jobs)[4]]
                space = 'This complete sequence needs about 1.5 GB free for import, review and reduction; 1.4 GB is available.'
                for jobid in stuck: jobs[jobid].update(state='failed', message='Import failed', error=space)
                await page.evaluate("""([key, ids, note]) => localStorage.setItem(key, JSON.stringify(JSON.parse(localStorage.getItem(key)).map(item => ids.includes(item.id) ? { ...item, state: 'failed', note, attempts: 2 } : item)))""",
                                    [f"exoplanet-world:auto-queue:2:{user['id']}", stuck, space + ' Tried 3 times.'])
                await page.reload()
                line = page.locator('.auto-banner')
                await page.wait_for_function("() => /2 failed · 2 bad data/.test(document.querySelector('.auto-banner')?.innerText ?? '')", timeout=120000)
                pills = "() => [...document.querySelectorAll('a.observation-row .job-state')].map(pill => pill.textContent).sort().join(',')"
                await asyncio.sleep(5)
                assert not retried, retried
                print('Stuck:', await line.inner_text(), '| pills:', await page.evaluate(pills), flush=True)
                before = (await page.evaluate(pills)).split(',')
                assert (before.count('failed'), before.count('ready'), before.count('bad data')) == (2, 0, 2), before
                await page.screenshot(path=str(args.output / 'picks-failed.png'), full_page=True)
                await page.locator('.auto-banner').first.screenshot(path=str(args.output / 'queue-line.png'))
                await page.get_by_role('button', name='Try failed again', exact=True).click()
                # Every failed label turns to ready at once, before the queue has reached each observation.
                await page.wait_for_function("() => !/ failed/.test(document.querySelector('.auto-banner')?.innerText ?? '')", timeout=30000)
                after = await page.evaluate(pills)
                print('Pressed:', await line.inner_text(), '| pills:', after, flush=True)
                # With a lane free the queue may already have started one of them.
                pressed = after.split(',')
                assert (pressed.count('failed'), pressed.count('ready') + pressed.count('running'), pressed.count('bad data')) == (0, 2, 2), after
                await page.screenshot(path=str(args.output / 'picks-retried.png'), full_page=True)
                # Opened while it waits, it says the same as its row: waiting to run again, with the last error.
                name = jobs[stuck[1]]['target']
                await page.locator('a.observation-row').filter(has_text=re.compile(re.escape(name) + r'(?!\d)')).click()
                await page.get_by_role('heading', name='Waiting to run again').wait_for(timeout=60000)
                opened = await page.locator('.single-task').inner_text()
                print('Opened:', ' | '.join(opened.split('\n')), flush=True)
                assert 'Last attempt:' in opened and 'stopped' not in opened.lower(), opened
                await page.screenshot(path=str(args.output / 'retry-waiting.png'))
                await page.goto(f'{origin}/observations')
                line = page.locator('.auto-banner')
                await line.wait_for(timeout=120000)
                for _ in range(90):
                    if set(retried) == set(stuck) and all(jobs[jobid]['state'] == 'queued' for jobid in stuck): break
                    await asyncio.sleep(1)
                text = await line.inner_text()
                print('After Try failed again:', text, 'retried:', len(retried), flush=True)
                assert set(retried) == set(stuck) and '2 bad data' in text and 'Try failed again' not in text, (retried, text)
                # Deleting: one button above the list takes every bad-data row after a second press. Both rows go
                # at once, and the second deletion starts while the account is still working on the first.
                before = await page.locator('.observation-row').count()
                assert await page.locator('a.observation-row button[aria-label^="Delete "]').count() == 2
                await page.get_by_role('button', name='Delete bad data (2)').click()
                await asyncio.sleep(0.3)
                assert await page.locator('.observation-row').count() == before and not deletions['asked'], 'The first press only asks'
                started = time.monotonic()
                await page.get_by_role('button', name='Delete 2', exact=True).click()
                await page.wait_for_function("count => document.querySelectorAll('.observation-row').length === count", arg=before - 2, timeout=1500)
                gone = time.monotonic() - started
                for _ in range(40):
                    if len(deletions['asked']) == 2: break
                    await asyncio.sleep(0.1)
                print(f'Deleted: both rows gone after {gone:.1f}s; requests open at once: {deletions["most"]}', flush=True)
                assert len(deletions['asked']) == 2 and deletions['most'] == 2 and deletions['open'] == 2, deletions
                await page.wait_for_function("() => !/bad data/.test(document.querySelector('.auto-banner')?.innerText ?? '')", timeout=30000)
                await asyncio.sleep(8)
                assert await page.locator('.observation-row').count() == before - 2 and deletions['open'] == 0, deletions
                assert not unexpected, unexpected
                print('PASS', flush=True)
                return
            expected = 1 if args.account else args.nights
            together = min(args.lanes or 6, expected)
            if args.account:
                # An import made earlier that the account is still downloading. Nothing was queued by hand.
                await page.get_by_role('link', name='Observations', exact=True).first.click()
                await page.locator('.observation-row').first.wait_for(timeout=120000)
                download['until'] = time.time() + 20
                await asyncio.sleep(5)
                first = await rows()
                assert len(first) == 1 and not queued(first[0]) and not running(first[0]) and 'Needs review' not in first[0] and 'failed' not in first[0].lower(), first
                print('Still downloading to the account, left alone:', first, flush=True)
            else:
                await page.goto(f'{origin}/observations/new')
                assert await page.get_by_role('switch', name='Auto mode', exact=True).is_checked(timeout=120000)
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
                await picker.set_input_files([dict(name=f'night-{index}.zip', mimeType='application/zip', buffer=archive) for index in range(1, args.nights + 1)])
                uploaded = time.monotonic()
                status = page.locator('.auto-banner')
                await status.wait_for(timeout=120000)
                # As many start as there are lanes, and the rest wait.
                waiting = args.nights - together
                # The banner states what is left; the run in progress is its second line.
                await page.wait_for_function("text => (document.querySelector('.auto-banner')?.innerText ?? '').includes(text)", arg=f'{waiting} waiting' if waiting else 'night-', timeout=120000)
                assert page.url == f'{origin}/observations/new', page.url
                print(f'{args.nights} ZIPs queued from the upload page without opening any:', await status.inner_text(), flush=True)
                await page.screenshot(path=str(args.output / 'queued.png'), full_page=True)
                # The queue is part of the observation list, not a list of its own.
                await status.get_by_role('link', name='Observations', exact=True).click()
                await page.locator('.observation-row').nth(1).wait_for(timeout=120000)
                assert not await page.locator('.auto-queue').count()

            if args.watch:
                # Opening the observation auto mode is on shows its ordinary review page, in this browser, taking its own steps.
                working = page.locator('.observation-row').filter(has_text='Auto mode:').first
                await working.wait_for(timeout=180000)
                # Opening it must not load the page again: that would stop the run here and ask to leave the page.
                dialogs = []
                page.on('dialog', lambda dialog: (dialogs.append(dialog.message), asyncio.ensure_future(dialog.dismiss())))
                await page.evaluate("() => { window.__samePage = true; }")
                await working.click()
                await page.wait_for_url(re.compile(r'/observations/[0-9a-f-]{36}'))
                assert await page.evaluate("() => window.__samePage === true"), 'opening the running observation loaded the page again'
                assert not dialogs, dialogs
                note = page.get_by_text('Auto mode is taking these steps.', exact=False)
                await note.wait_for(timeout=300000)
                assert not await page.get_by_role('button', name='Open locally', exact=False).count(), 'asked where to run a queued observation'
                assert not await page.get_by_text('Auto mode is reviewing this observation', exact=False).count()
                watched, until = [], time.time() + 600
                while time.time() < until and await note.count():
                    headings = [text.strip() for text in await page.locator('main h1, main h2').all_inner_texts()][:3]
                    if headings != (watched[-1] if watched else None):
                        watched.append(headings); print(time.strftime('%H:%M:%S'), 'review page:', headings, flush=True)
                        await page.screenshot(path=str(args.output / f'watched-{len(watched)}.png'), full_page=True)
                    await asyncio.sleep(0.5)
                assert not await note.count(), 'the review page never finished its steps'
                assert any('Exclude' in ' '.join(entry) or 'stars' in ' '.join(entry).lower() for entry in watched), watched
                await asyncio.sleep(3)
                print('After the steps:', [text.strip() for text in await page.locator('main h1, main h2').all_inner_texts()][:3], flush=True)
                await page.screenshot(path=str(args.output / 'watched-after.png'), full_page=True)
                await page.get_by_role('link', name='Observations', exact=True).first.click()
                await page.locator('.observation-row').nth(1).wait_for(timeout=120000)
                assert await page.evaluate("() => window.__samePage === true"), 'going back to Observations loaded the page again'
                assert not dialogs, dialogs
                print('Opened the running observation and came back without loading the page again', flush=True)

            if args.reload:
                # The queue, its place in it and the observation's saved copy all outlive the page.
                for stage, pattern in (('inspection', r'Auto mode: (?!Opening)'), ('EXOTIC', r'Auto mode: (Testing photometry|EXOTIC|Running EXOTIC|Fitting)')):
                    row = page.locator('.observation-row').filter(has_text=re.compile(pattern)).first
                    await row.wait_for(timeout=600000)
                    before = await rows()
                    await page.reload()
                    await page.locator('.observation-row').nth(1).wait_for(timeout=120000)
                    await asyncio.sleep(8)
                    print(f'Reloaded during {stage}. Before:', before, 'After:', await rows(), 'Summary:', await page.locator('.auto-banner').all_inner_texts(), flush=True)
                    print('  rows:', await page.locator('.observation-row').evaluate_all("items => items.map(item => [item.getAttribute('href').slice(-6), item.innerText.replace(/\\s+/g, ' ').slice(0, 60)])"), flush=True)
                    print('  queue:', await page.evaluate("() => Object.entries(localStorage).filter(([key]) => key.includes('auto-queue')).map(([, value]) => JSON.parse(value).map(item => [item.id.slice(-6), item.name, item.state, item.note ?? '', item.retried ?? false]))"), flush=True)
                    print('  account:', {key[-6:]: (job.get('state'), job.get('progress'), job.get('target')) for key, job in jobs.items()}, 'problems:', problems, flush=True)
                    await page.screenshot(path=str(args.output / f'reloaded-{stage}.png'), full_page=True)

            seen, deadline, shot, began = [], time.time() + args.minutes * 60, False, False
            while time.time() < deadline:
                current = await rows()
                if current != (seen[-1] if seen else None): seen.append(current); print(time.strftime('%H:%M:%S'), current, flush=True)
                began = began or any(queued(row) or running(row) for row in current)
                if not shot and any(running(row) for row in current) and (args.account or any(queued(row) for row in current)):
                    shot = True; await page.screenshot(path=str(args.output / 'running.png'), full_page=True)
                if began and len(current) == expected and not any(queued(row) or running(row) for row in current): break
                await asyncio.sleep(1)
            final = await rows()
            await page.screenshot(path=str(args.output / 'finished.png'), full_page=True)
            assert began and len(final) == expected and not any(queued(row) or running(row) for row in final), final
            most = max(sum(running(row) for row in snapshot) for snapshot in seen)
            assert most <= together, f'{most} observations ran at once with {together} lanes'
            if together > 1 and not args.reload and not args.watch: assert most == together, f'only {most} of {together} lanes were used at once'
            if not args.account: print(f'Lanes: {together}; most at once: {most}; from upload to the last result: {time.monotonic() - uploaded:.0f} s', flush=True)
            assert not any('failed' in row.lower() for row in final), final
            assert not download['refused'], 'the files were asked for before the account had them'
            print('Queue settled:', final, flush=True)
            print('Summary:', await page.locator('.auto-banner').all_inner_texts(), flush=True)
            states = {key: job.get('state') for key, job in jobs.items()}
            print('Observation states reported to the account:', states, 'solver calls:', len(solves), flush=True)
            # Every run the queue started is recorded as reviewed by auto mode.
            finished = sum('SUCCEEDED' in row for row in final)
            assert len(reviewers) >= finished and set(reviewers.values()) <= {'auto'}, reviewers

            await page.locator('.observation-row').first.click()
            await page.wait_for_url(re.compile(r'/observations/[0-9a-f-]{36}'))
            await page.locator('main h1, main h2').first.wait_for(timeout=180000)
            await asyncio.sleep(20)
            print('Opened from the queue:', [text.strip() for text in await page.locator('main h1, main h2').all_inner_texts()][:4], flush=True)
            await page.screenshot(path=str(args.output / 'opened.png'), full_page=True)
            if 'Needs review' in final[0]:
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
