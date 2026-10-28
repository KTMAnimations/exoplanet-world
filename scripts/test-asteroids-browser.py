#!/usr/bin/env python3
"""Verify the real Asteroids UI against the isolated real-science fixture.

Only the account boundary is replaced. Nothing writes to a production database.
"""
import argparse
import asyncio
import json
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import async_playwright

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--base-url',default='http://localhost:3112')
parser.add_argument('--worker-url',default='http://127.0.0.1:8112')
parser.add_argument('--output',type=Path,default=Path('output/playwright/asteroids'))
args=parser.parse_args()
for url in [args.base_url,args.worker_url]:
    if urlparse(url).hostname not in {'localhost','127.0.0.1','::1'}:parser.error('Use loopback fixtures only')
args.output.mkdir(parents=True,exist_ok=True)
OWNER='e212b671-8112-4112-8112-000000000001'


async def main():
    async with async_playwright() as p:
        browser=await p.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True)
        context=await browser.new_context(viewport={'width':1360,'height':1050},reduced_motion='reduce')
        errors=[]
        async def routes(route):
            path=urlparse(route.request.url).path
            if path=='/api/auth/session':
                return await route.fulfill(json={'user':{'id':OWNER,'email':'fixture@example.invalid','observerCode':'TEST','aavsoProfile':None}})
            if path=='/api/jobs':return await route.fulfill(json={'jobs':[]})
            if path=='/api/discovery/access':return await route.fulfill(json={'signed_in':True,'unlocked':True})
            if path.startswith('/api/asteroids/'):
                url=args.worker_url+'/asteroids/'+OWNER+'/'+path.removeprefix('/api/asteroids/')
                response=await context.request.fetch(url,method=route.request.method,headers={'Authorization':'Bearer asteroid-fixture-only','Content-Type':'application/json'},data=route.request.post_data,timeout=90000)
                return await route.fulfill(response=response)
            # Other dashboard panels are not part of this fixture.
            if path.startswith('/api/'):
                return await route.fulfill(status=200,json={})
            return await route.continue_()
        await context.route('**/api/**',routes)
        page=await context.new_page()
        page.on('pageerror',lambda e:errors.append(str(e)))
        await page.goto(args.base_url+'/discover?source=asteroids',wait_until='domcontentloaded')
        await page.get_by_role('heading',name='Asteroids',exact=True).wait_for(timeout=60000)
        await page.get_by_text('How accurate is this?',exact=True).wait_for(timeout=30000)
        if await page.get_by_role('button',name='Load sequence',exact=True).is_visible():
            await page.get_by_role('button',name='Load sequence',exact=True).click()
        await page.get_by_role('heading',name='Does the object move consistently?',exact=True).wait_for(timeout=180000)
        await page.locator('img[alt^="DECam exposure"]').first.wait_for(timeout=180000)
        await page.wait_for_function("Array.from(document.querySelectorAll('img[alt^=\"DECam exposure\"]')).every(i=>i.complete&&i.naturalWidth>0)")
        await page.get_by_role('button',name='Play frames',exact=True).click()
        await page.get_by_role('button',name='Pause frames',exact=True).wait_for()
        await page.wait_for_timeout(1400)
        await page.get_by_role('button',name='Pause frames',exact=True).click()
        await page.get_by_role('checkbox',name='Invert',exact=True).check()
        await page.get_by_role('checkbox',name='Invert',exact=True).uncheck()
        await page.get_by_role('button',name='Keep for follow-up',exact=True).click()
        await page.get_by_text('Decision saved.',exact=False).wait_for()
        await page.screenshot(path=str(args.output/'desktop.png'),full_page=True)
        await page.reload(wait_until='domcontentloaded')
        await page.get_by_role('button',name='Keep for follow-up',exact=True).wait_for(timeout=30000)
        await page.wait_for_function("document.querySelector('button[aria-pressed=\"true\"]') && Array.from(document.querySelectorAll('button')).some(b=>b.textContent.includes('Keep for follow-up')&&b.getAttribute('aria-pressed')==='true')")
        await page.get_by_text('How accurate is this?',exact=True).click()
        assert '1521 associations' in await page.locator('body').inner_text()
        assert '954 / 954' in await page.locator('body').inner_text()
        assert 'Still unvalidated:' in await page.locator('body').inner_text()
        await page.screenshot(path=str(args.output/'accuracy.png'),full_page=True)
        await page.get_by_text('Sequence and evidence',exact=True).click()
        export=page.get_by_role('link',name='Export evidence and reviews',exact=True)
        href=await export.get_attribute('href')
        # Fetch through the worker counterpart; the browser's API fetch route is
        # independently covered above and the Next proxy has its own tests.
        evidence=await context.request.get(args.worker_url+'/asteroids/'+OWNER+'/'+href.removeprefix('/api/asteroids/'),headers={'Authorization':'Bearer asteroid-fixture-only'})
        assert evidence.ok
        record=await evidence.json()
        assert any(t.get('review',{}).get('decision')=='keep' for t in record['result']['tracks'] if t.get('review'))
        assert record['result']['source']['sha256']
        await page.get_by_text('How accurate is this?',exact=True).click()
        await page.set_viewport_size({'width':390,'height':844})
        await page.screenshot(path=str(args.output/'mobile.png'),full_page=True)
        assert await page.evaluate('document.documentElement.scrollWidth<=window.innerWidth'),'Mobile overflow'
        await page.get_by_role('button',name='Next track',exact=True).click()
        await page.get_by_role('heading',name='Does the object move consistently?',exact=True).wait_for()
        await page.get_by_role('button',name='Unsure',exact=True).click()
        await page.get_by_text('Decision saved.',exact=False).wait_for()
        assert not errors,errors
        report={'real_archive_sequence':record['dataset'],'tracks':len(record['result']['tracks']),
                'real_exposure_images':True,'blink_controls':True,'saved_review_survives_reload':True,
                'unresolved_accuracy_visible':True,'private_evidence_export':True,'mobile_no_overflow':True,'page_errors':errors}
        (args.output/'report.json').write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps(report,indent=2))
        await context.close();await browser.close()

asyncio.run(main())
