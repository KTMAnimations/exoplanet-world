#!/usr/bin/env python3
"""Loopback UI test with real archive frames and real persisted reviews.

Three known archive tracks are presented as unmatched ONLY in intercepted UI
responses, to exercise decisions without inventing production discoveries.
Stored scientific results and exports retain their original catalog identities.
"""
import argparse
import asyncio
import json
from pathlib import Path
from urllib.parse import urlparse
from playwright.async_api import async_playwright

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--base-url', default='http://localhost:3112')
parser.add_argument('--worker-url', default='http://127.0.0.1:8112')
parser.add_argument('--output', type=Path, default=Path('output/playwright/asteroids'))
args = parser.parse_args()
for url in [args.base_url, args.worker_url]:
    if urlparse(url).hostname not in {'localhost', '127.0.0.1', '::1'}:
        parser.error('Use loopback fixtures only')
args.output.mkdir(parents=True, exist_ok=True)
OWNER = 'e212b671-8112-4112-8112-000000000001'
HEADERS = {'Authorization': 'Bearer asteroid-fixture-only', 'Content-Type': 'application/json'}


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless=True)
        context = await browser.new_context(viewport={'width': 1440, 'height': 1050}, reduced_motion='no-preference')
        worker = args.worker_url + '/asteroids/' + OWNER
        response = await context.request.get(worker + '/jobs', headers=HEADERS)
        reference = next(j for j in (await response.json())['items'] if j['dataset'] == 'DEC16A_20160503_8b7587f-VR-120357S')
        response = await context.request.get(worker + '/jobs/' + reference['id'], headers=HEADERS)
        record = await response.json()
        ids = [t['id'] for t in record['result']['tracks'] if t['images']['state'] == 'ready'][:3]
        assert len(ids) == 3, 'Prepare three real archive image sequences in the isolated fixture first'
        for identity in ids:
            reset = await context.request.post(worker+'/jobs/'+reference['id']+'/tracks/'+identity+'/review', headers=HEADERS, data=json.dumps({'decision':'unreviewed','observer_code':'TEST','reviewer_id':OWNER}))
            assert reset.ok
        survey = {'cursor': 1, 'searched': 1, 'failed': 0, 'known': 0, 'unchecked': 0, 'duplicates': 0, 'total': 1, 'batch': 1}
        state = {'unavailable': False, 'fail_save': False, 'unlocked': True, 'saves': 0, 'catalog_only': False}
        release_frame = asyncio.Event()
        errors = []

        async def routes(route):
            path = urlparse(route.request.url).path
            if path.startswith('/api/browser/runtime/'):
                return await route.continue_()
            if path == '/api/auth/session':
                return await route.fulfill(json={'user': {'id': OWNER, 'email': 'fixture@example.invalid', 'observerCode': 'TEST', 'aavsoProfile': None}})
            if path == '/api/jobs': return await route.fulfill(json={'jobs': []})
            if path == '/api/discovery/access':
                if route.request.method == 'DELETE': state['unlocked'] = False
                return await route.fulfill(json={'signed_in': True, 'unlocked': state['unlocked']})
            if path.startswith('/api/asteroids/'):
                if path.endswith('/frames/4'): await release_frame.wait()
                body = route.request.post_data
                if path.endswith('/review'):
                    state['saves'] += 1
                    if state['fail_save']: return await route.fulfill(status=503, json={'error': 'Fixture save unavailable. Retry.'})
                    # Match the separately tested Next authenticated-session boundary.
                    body = json.dumps({**json.loads(body), 'observer_code': 'TEST', 'reviewer_id': OWNER})
                response = await context.request.fetch(worker + '/' + path.removeprefix('/api/asteroids/'), method=route.request.method, headers=HEADERS, data=body, timeout=90000)
                if route.request.method == 'GET' and path.endswith('/jobs'):
                    # This legacy review fixture bypasses default-queue migration; the separate
                    # device integration test exercises the new computation path.
                    # Include an old catalog job to prove it is excluded by the UI.
                    return await route.fulfill(json={'items': [{**reference, 'execution': 'browser', 'mode': 'images', 'survey': survey, 'search': {'date': '2016-05-04', 'ra': 205.18, 'dec': -12.92, 'width_arcmin': 6}}, {**reference, 'id': '11111111-1111-4111-8111-111111111111'}]})
                if route.request.method == 'GET' and path.endswith('/jobs/' + reference['id']):
                    data = await response.json()
                    data.update(mode='images', survey=survey, search={'date': '2016-05-04', 'ra': 205.18, 'dec': -12.92, 'width_arcmin': 6})
                    tracks = [t for t in data['result']['tracks'] if t['id'] in ids]
                    for t in tracks:
                        t['catalog_status'] = 'catalog_match' if state['catalog_only'] else 'unmatched'
                        if state['unavailable']: t['images'] = {'state': 'unavailable'}
                    # Neither known, unchecked nor ambiguous tracks are reviewable.
                    tracks += [{**tracks[0], 'id': f'{i:020x}', 'catalog_status': status} for i, status in enumerate(['catalog_match', 'unchecked', 'ambiguous'])]
                    data['result']['tracks'] = tracks
                    # Explicit orbit-test metadata; legacy catalog rows have no centroid errors.
                    data['result'].update(coordinate_frame='ICRS', time_scale='UTC', observatory={'mpc_code': 'W84'})
                    for t in tracks:
                        for o in t['observations']: o['uncertainty_arcsec'] = .3
                    return await route.fulfill(json=data)
                return await route.fulfill(response=response)
            if path.startswith('/api/'): return await route.fulfill(json={})
            await route.continue_()

        await context.route('**/api/**', routes)
        page = await context.new_page()
        page.on('pageerror', lambda e: errors.append(str(e)))
        await page.goto(args.base_url + '/discover?source=asteroids', wait_until='domcontentloaded')
        await page.get_by_role('heading', name='Asteroids', exact=True).wait_for(timeout=60000)
        assert urlparse(page.url).path == '/asteroids'
        assert await page.get_by_role('combobox', name='Asteroid source').count() == 0
        images = page.locator('img[alt^="DECam exposure"]')
        await images.first.wait_for(state='attached', timeout=30000)
        await page.wait_for_timeout(700)
        assert await page.get_by_role('button', name='Play frames', exact=True).is_disabled()
        assert await page.get_by_role('button', name='Yes', exact=True).count() == 0
        release_frame.set()
        await page.get_by_role('button', name='Pause frames', exact=True).wait_for()
        slider = page.get_by_role('slider', name='Exposure frame')
        initial = await slider.input_value()
        await page.wait_for_function('(v)=>document.querySelector(\'input[aria-label="Exposure frame"]\').value!==v', arg=initial)
        await page.get_by_role('button', name='Pause frames', exact=True).click()
        paused = await slider.input_value(); await page.wait_for_timeout(800)
        assert await slider.input_value() == paused
        nav = page.get_by_role('region', name='Asteroid review')
        await page.get_by_role('button', name='Yes', exact=True).click()
        await nav.get_by_text('2 / 3', exact=True).wait_for()
        await page.get_by_role('button', name='Pause frames', exact=True).wait_for()
        await page.get_by_text('Orbit results ·', exact=False).click()
        await page.get_by_text('More nights needed', exact=True).first.wait_for(timeout=180000)
        await page.screenshot(path=str(args.output/'local-orbit-result.png'), full_page=True)
        await page.get_by_role('button', name='Previous object', exact=True).click()
        await page.get_by_role('button', name='Yes', exact=True).wait_for()
        assert await page.get_by_role('button', name='Yes', exact=True).get_attribute('aria-pressed') == 'true'
        await page.get_by_text('Saved · TEST.', exact=False).wait_for()
        await page.get_by_role('button', name='Artifact', exact=True).click()
        await nav.get_by_text('2 / 3', exact=True).wait_for()
        assert await page.get_by_text('Orbit results ·', exact=False).count() == 0
        await page.get_by_role('button', name='Unsure', exact=True).wait_for()
        state['fail_save'] = True
        await page.get_by_role('button', name='Unsure', exact=True).click()
        await page.get_by_role('alert').wait_for()
        assert await nav.get_by_text('2 / 3', exact=True).is_visible()
        state['fail_save'] = False
        await page.get_by_role('button', name='Unsure', exact=True).click()
        await nav.get_by_text('3 / 3', exact=True).wait_for()
        await page.get_by_role('button', name='Yes', exact=True).wait_for()
        # Two synchronous clicks must issue one write and advance only once.
        before = state['saves']
        await page.get_by_role('button', name='Yes', exact=True).evaluate('(b)=>{b.click();b.click()}')
        await page.get_by_text('Review complete. Go back to change a decision.', exact=True).wait_for()
        assert state['saves'] == before + 1
        await page.get_by_role('button', name='Previous object', exact=True).click()
        await page.get_by_role('button', name='Yes', exact=True).wait_for()
        assert await page.get_by_role('button', name='Yes', exact=True).get_attribute('aria-pressed') == 'true'
        await page.get_by_role('button', name='Undo', exact=True).click()
        await page.wait_for_function('document.querySelector(\'button[aria-pressed="true"]\')===null')
        assert await nav.get_by_text('3 / 3', exact=True).is_visible()
        await page.reload(wait_until='domcontentloaded')
        await nav.get_by_text('3 / 3', exact=True).wait_for()
        await page.get_by_role('button', name='Previous object', exact=True).click()
        await page.get_by_role('button', name='Previous object', exact=True).click()
        await page.get_by_role('button', name='Artifact', exact=True).wait_for()
        assert await page.get_by_role('button', name='Artifact', exact=True).get_attribute('aria-pressed') == 'true'
        export = await context.request.get(worker + '/jobs/' + reference['id'] + '/export', headers=HEADERS)
        evidence = await export.json()
        review = next(t for t in evidence['result']['tracks'] if t['id'] == ids[0])['review']
        assert review['decision'] == 'artifact' and review['observer_code'] == 'TEST' and review['reviewer_id'] == OWNER
        assert any(r['decision'] == 'keep' and r.get('observer_code') == 'TEST' for r in review['history'])
        await page.screenshot(path=str(args.output/'desktop.png'), full_page=True)
        await page.set_viewport_size({'width': 390, 'height': 844})
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        await page.screenshot(path=str(args.output/'mobile.png'), full_page=True)
        await page.emulate_media(reduced_motion='reduce'); await page.reload(wait_until='domcontentloaded')
        await page.get_by_role('button', name='Play frames', exact=True).wait_for()
        initial = await slider.input_value(); await page.wait_for_timeout(800)
        assert await slider.input_value() == initial
        state['unavailable'] = True; await page.reload(wait_until='domcontentloaded')
        await page.get_by_text('Images unavailable.', exact=True).wait_for()
        assert await page.get_by_role('button', name='Yes', exact=True).count() == 0
        assert await images.count() == 0
        state['unavailable'] = False; state['catalog_only'] = True
        await page.reload(wait_until='domcontentloaded')
        await page.get_by_text('No unmatched candidates in the searched fields.', exact=False).wait_for()
        assert await page.get_by_role('button', name='Yes', exact=True).count() == 0
        await page.get_by_text('What to look for', exact=True).click()
        guide = page.get_by_alt_text('Known asteroid marked by a circle moving between five real DECam exposures')
        assert await guide.get_attribute('src') == '/asteroids/guide.png'
        await page.get_by_role('button', name='Play example', exact=True).click()
        assert await guide.get_attribute('src') == '/asteroids/guide.gif'
        await page.screenshot(path=str(args.output/'known-excluded-guide.png'), full_page=True)
        await page.get_by_role('button', name='Lock', exact=True).click()
        await page.get_by_role('heading', name='Coming soon', exact=True).wait_for()
        assert not errors, errors
        report = {'real_archive_frames': True, 'UI_status_fixture_only': True, 'auto_next_all_three': True, 'back_revision_and_undo': True, 'save_failure_stays_put': True, 'double_click_single_write': True, 'session_code_persisted_and_exported': True, 'revision_history_preserved': True, 'catalog_uncertain_and_legacy_excluded': True, 'autoplay_complete_images_only': True, 'reduced_motion': True, 'mobile_no_overflow': True, 'known_guide': True, 'local_orbit_after_yes': True, 'orbit_removed_on_revision': True, 'page_errors': errors}
        (args.output/'report.json').write_text(json.dumps(report, indent=2)+'\n')
        print(json.dumps(report, indent=2))
        await context.close(); await browser.close()

asyncio.run(main())
