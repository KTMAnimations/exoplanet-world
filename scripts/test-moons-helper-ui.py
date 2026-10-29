"""Exercise the packaged native helper controls with actual numerical children."""
import asyncio
import json
import os
from pathlib import Path

from playwright.async_api import async_playwright

BASE = os.environ.get('MOONS_HELPER_URL', 'http://127.0.0.1:8872')
ROOT = Path(__file__).resolve().parents[1]


async def wait_state(page, predicate, timeout=90):
    end = asyncio.get_running_loop().time() + timeout
    state = None
    while asyncio.get_running_loop().time() < end:
        state = await page.evaluate("fetch('/api/local/moons').then(r=>r.json())")
        if predicate(state): return state
        await asyncio.sleep(.5)
    raise AssertionError(state)


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel='chrome', headless=True)
        page = await browser.new_page(viewport={'width': 1280, 'height': 1000})
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        await page.goto(BASE)
        await page.get_by_role('heading', name='Exomoons', exact=True).wait_for()
        await page.get_by_text('Resource settings', exact=True).click()
        auto = page.get_by_role('checkbox', name='Automatic CPU and memory')
        assert await auto.is_checked()
        assert await page.get_by_role('combobox', name='Exomoons CPU workers').count() == 0
        await auto.click()
        await wait_state(page, lambda state: not state['automatic'])
        await page.get_by_role('combobox', name='Exomoons CPU workers').select_option('2')
        await wait_state(page, lambda state: state['workers'] == 2)
        await auto.click()
        await wait_state(page, lambda state: state['automatic'])
        await page.request.post(BASE + '/__test/foreground/true')
        await page.get_by_role('button', name='Start Exomoons', exact=True).click()
        await page.get_by_text('Waiting for the observation reduction.', exact=True).wait_for()
        state = await page.evaluate("fetch('/api/local/moons').then(r=>r.json())")
        assert state['running_count'] == 0
        await page.request.post(BASE + '/__test/foreground/false')
        await wait_state(page, lambda state: state['submitted'] > 0)
        await page.get_by_role('button', name='Pause Exomoons', exact=True).click()
        await wait_state(page, lambda state: not state['enabled'] and state['running_count'] == 0, 40)
        await page.get_by_role('button', name='Start Exomoons', exact=True).wait_for()
        state = await page.evaluate("fetch('/api/local/moons').then(r=>r.json())")
        assert state['submitted'] > 0 and state['cache']['stored_bytes'] <= state['cache']['limit_bytes']
        assert not state['error'], state
        assert not errors, errors
        await page.get_by_text(f"0 of {state['workers']} workers active · {state['submitted']} contributions accepted", exact=True).wait_for()
        output = ROOT / 'output/moons-ui'
        output.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(output / 'helper-desktop.png'), full_page=True)
        await page.set_viewport_size({'width': 390, 'height': 844})
        assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        await page.screenshot(path=str(output / 'helper-mobile.png'), full_page=True)
        report = {'state': state, 'errors': errors, 'foreground_yield': 'passed', 'resource_controls': 'passed'}
        (output / 'helper-lifecycle.json').write_text(json.dumps(report, indent=2))
        print(json.dumps(report), flush=True)
        await browser.close()


if __name__ == '__main__':
    asyncio.run(main())
