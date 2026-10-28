"""Full Next UI + real Pyodide workers against the isolated moons-api fixture.

Start the fixture and an isolated Next dev/build server as documented in
docs/moons-implementation.md. The supplied base URL must match its app origin.
"""
import asyncio
import json
import os
from pathlib import Path

import httpx
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get('MOONS_UI_URL', 'http://localhost:3111')
BACKEND = os.environ.get('MOONS_FIXTURE_URL', 'http://127.0.0.1:8811')


async def eventually(test, timeout=90):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        result = await test()
        if result:
            return result
        await asyncio.sleep(.2)
    raise AssertionError('Timed out waiting for browser Moons state')


async def main():
    output = ROOT / 'output/moons-ui'
    output.mkdir(parents=True, exist_ok=True)
    errors, assignment_requests, results, rejected = [], [], [], []
    gate = asyncio.Event()
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel='chrome', headless=True)
        first = await browser.new_context(viewport={'width': 1440, 'height': 1000})
        other = await browser.new_context(viewport={'width': 1440, 'height': 1000})
        contexts = [first, other]

        async def intercept(route):
            request = route.request
            if '/inputs/' in request.url:
                await gate.wait()
                try:
                    await route.continue_()
                except Exception:
                    pass  # A paused worker deliberately cancelled its request.
                return
            if request.url.endswith('/poll') and request.method == 'POST':
                response = await route.fetch()
                if response.ok:
                    value = await response.json()
                    if value.get('assignment'):
                        assignment_requests.append((request.post_data_json, value['assignment']))
                else:
                    rejected.append((response.status, await response.text()))
                await route.fulfill(response=response)
                return
            if request.url.endswith('/results'):
                response = await route.fetch()
                value = await response.json()
                results.append((response.status, value))
                if len(results) == 1 and response.ok:
                    await route.fulfill(status=503, content_type='application/json', body='{"error":"Test: receipt response lost"}')
                else:
                    await route.fulfill(response=response)
                return
            await route.continue_()

        for context in contexts:
            await context.route('**/api/moons/contribute/**', intercept)
        pages = [await first.new_page(), await other.new_page()]
        for page in pages:
            page.on('pageerror', lambda error: errors.append(str(error)))
            await page.goto(BASE + '/moons')
            await page.get_by_role('button', name='Start contributing', exact=True).wait_for()
        assert not assignment_requests, 'Viewing a page must not claim compute'
        for page in pages:
            await page.get_by_role('button', name='Start contributing', exact=True).click()
        async def both(): return len(assignment_requests) >= 2
        await eventually(both)
        old_body, old_task = assignment_requests[0]
        assert len({assignment['id'] for _, assignment in assignment_requests[:2]}) == 2

        # A same-profile second tab waits for the shared CPU worker, without
        # stealing the first tab's fenced scientific assignment.
        second_tab = await first.new_page()
        second_tab.on('pageerror', lambda error: errors.append(str(error)))
        await second_tab.goto(BASE + '/moons')
        await second_tab.get_by_role('button', name='Start contributing', exact=True).click()
        await second_tab.get_by_text('Waiting for another tab…', exact=True).wait_for()
        # Assignment response order can vary; identify the first context from
        # its signed status rather than assuming the faster tab came first.
        state = await pages[0].evaluate("fetch('/api/moons/contribute/status').then(r=>r.json())")
        old_body, old_task = next((body, task) for body, task in assignment_requests if body['instance'] == state['peer']['instance'])
        await pages[0].get_by_role('button', name='Pause contribution', exact=True).click()
        await pages[0].get_by_role('button', name='Resume contribution', exact=True).wait_for(timeout=40000)
        stale = await pages[0].evaluate("""async value => {
          const r=await fetch('/api/moons/contribute/tasks/'+value.task+'/checkpoint', {
            method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(value.body)});
          return r.status;
        }""", {'task': old_task['id'], 'body': {'instance': old_body['instance'], 'attempt': old_task['attempt'], 'revision': 1, 'data': {}}})
        assert stale == 409, stale
        async def replacement(): return len(assignment_requests) >= 3
        await eventually(replacement)
        assert assignment_requests[-1][1]['id'] == old_task['id']
        assert assignment_requests[-1][1]['attempt'] != old_task['attempt']
        gate.set()
        async def published(): return len([item for item in results if item[0] == 200]) >= 3 and any(value.get('duplicate') for status, value in results if status == 200)
        await eventually(published)
        assert any(value.get('duplicate') for status, value in results if status == 200), results
        for page in (second_tab, pages[1]):
            await page.get_by_role('button', name='Pause contribution', exact=True).click()
            await page.get_by_role('button', name='Resume contribution', exact=True).wait_for(timeout=40000)

        # The owner sees accepted work after a reload; a run opens its own plot.
        await second_tab.reload()
        await second_tab.get_by_role('button', name='View completed tasks', exact=True).last.click()
        completed=second_tab.get_by_role('region', name='Completed tasks')
        await completed.get_by_role('link').first.wait_for()
        await completed.get_by_role('link').first.click()
        await second_tab.locator('#light-curves [data-plot-ready=true]').wait_for()
        assert await second_tab.evaluate('window.Bokeh.version') == '3.4.1'
        assert not await second_tab.get_by_label('Planet + fitted exomoon', exact=True).count()
        await second_tab.goto(BASE + '/moons')
        await second_tab.get_by_role('button', name='Completed runs', exact=True).click()
        await second_tab.get_by_role('link', name='View results', exact=True).first.click()
        await second_tab.locator('#light-curves [data-plot-ready=true]').wait_for()
        await second_tab.screenshot(path=str(output / 'completed-measurement.png'), full_page=True)

        # Real catalogue controls, target evidence and mobile layout.
        page = pages[0]
        await page.get_by_role('searchbox', name='Search planets by name').fill('does-not-exist')
        await page.get_by_text('No matching planets.', exact=True).wait_for()
        await page.get_by_role('searchbox', name='Search planets by name').fill('Synthetic validation 0')
        await page.get_by_role('link', name='Synthetic validation 0 b', exact=True).wait_for()
        await page.screenshot(path=str(output / 'desktop-search.png'), full_page=True)
        await page.get_by_role('link', name='Synthetic validation 0 b', exact=True).click()
        await page.get_by_role('heading', name='Synthetic validation 0 b').wait_for()
        await page.get_by_role('button', name='Export evidence').wait_for()
        async with page.expect_download() as download:
            await page.get_by_role('button', name='Export evidence').click()
        saved = await download.value
        evidence = json.loads(Path(await saved.path()).read_text())
        assert evidence['target']['catalogue']['provider'] == 'SYNTHETIC LOCAL VALIDATION'
        await page.screenshot(path=str(output / 'desktop-evidence.png'), full_page=True)
        await page.set_viewport_size({'width': 390, 'height': 844})
        assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        await page.screenshot(path=str(output / 'mobile-evidence.png'), full_page=True)
        await page.goto(BASE + '/moons')
        await page.get_by_role('link', name='Synthetic validation 0 b', exact=True).wait_for()
        await page.screenshot(path=str(output / 'mobile-catalogue.png'), full_page=True)
        assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        assert not errors, errors
        assert not rejected, rejected
        async with httpx.AsyncClient() as client:
            state = (await client.get(BACKEND + '/__test/state')).json()
        assert len({lease['task'] for lease in state['leases']}) == len(state['leases'])
        report = {'assignments': [{'task': task['id'], 'attempt': task['attempt']} for _, task in assignment_requests],
                  'publication_responses': results, 'stale_checkpoint_status': stale,
                  'browser_errors': errors, 'desktop_mobile_layout': 'passed', 'survey': state['ledger'] if 'ledger' in state else state.get('tasks')}
        (output / 'browser-lifecycle.json').write_text(json.dumps(report, indent=2))
        print(json.dumps(report), flush=True)
        await browser.close()


if __name__ == '__main__':
    asyncio.run(main())
