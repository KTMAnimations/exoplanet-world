#!/usr/bin/env python3
"""Verify the real Asteroids UI against the isolated real-science fixture.

The account boundary and one explicit missing-image case are replaced. Nothing writes to a production database.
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
        context=await browser.new_context(viewport={'width':1440,'height':1050},reduced_motion='no-preference')
        errors=[]
        image_state={"unavailable":False}
        access={"unlocked":True}
        release_frame=asyncio.Event()
        inflight=set()
        async def routes(route):
            task=asyncio.current_task()
            inflight.add(task)
            try:await handle_route(route)
            finally:inflight.discard(task)
        async def handle_route(route):
            path=urlparse(route.request.url).path
            if path=='/api/auth/session':
                return await route.fulfill(json={'user':{'id':OWNER,'email':'fixture@example.invalid','observerCode':'TEST','aavsoProfile':None}})
            if path=='/api/jobs':return await route.fulfill(json={'jobs':[]})
            if path=='/api/discovery/access':
                if route.request.method=='DELETE':access['unlocked']=False
                return await route.fulfill(json={'signed_in':True,**access})
            if path.startswith('/api/asteroids/'):
                if path.endswith('/frames/4'):await release_frame.wait()
                url=args.worker_url+'/asteroids/'+OWNER+'/'+path.removeprefix('/api/asteroids/')
                response=await context.request.fetch(url,method=route.request.method,headers={'Authorization':'Bearer asteroid-fixture-only','Content-Type':'application/json'},data=route.request.post_data,timeout=90000)
                if image_state['unavailable'] and route.request.method=='GET' and '/jobs/' in path and not path.endswith('/export') and '/tracks/' not in path:
                    record=await response.json()
                    for track in record.get('result',{}).get('tracks',[]):
                        track['images']={'state':'unavailable','message':'Fixture: missing exposures'}
                    return await route.fulfill(json=record)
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
        assert urlparse(page.url).path=='/asteroids',page.url
        assert await page.locator('.site-nav a[href="/asteroids"].nav-item--active').count()==1
        assert await page.get_by_text('Public archive',exact=True).is_visible()
        # Select the reference archive sequence even after the image-search
        # portion of an earlier run has saved a newer job.
        saved=await context.request.get(args.worker_url+'/asteroids/'+OWNER+'/jobs',headers={'Authorization':'Bearer asteroid-fixture-only'})
        reference=next((j for j in (await saved.json())['items'] if j['dataset']=='DEC16A_20160503_8b7587f-VR-120357S'),None)
        if reference:
            await page.locator('details summary').click()
            await page.get_by_role('combobox',name='Saved sequence').select_option(reference['id'])
            await page.locator('details summary').click()
        else:
            await page.get_by_role('combobox',name='Asteroid source').select_option('catalog')
        if await page.get_by_role('button',name='Load sequence',exact=True).is_visible():
            await page.get_by_role('button',name='Load sequence',exact=True).click()
        await page.locator('img[alt^="DECam exposure"]').first.wait_for(state='attached',timeout=180000)
        await page.wait_for_timeout(900)
        assert await page.get_by_role('button',name='Play frames',exact=True).is_disabled()
        assert await page.get_by_role('button',name='Keep',exact=True).count()==0
        assert await page.get_by_role('slider',name='Exposure frame').input_value()=='0'
        release_frame.set()
        await page.get_by_role('heading',name='Moving object?',exact=True).wait_for(timeout=30000)
        images=page.locator('img[alt^="DECam exposure"]')
        assert await images.count()>=4
        await page.wait_for_function("Array.from(document.querySelectorAll('img[alt^=\"DECam exposure\"]')).every(i=>i.complete&&i.naturalWidth>0)")
        await page.get_by_role('button',name='Pause frames',exact=True).wait_for()
        slider=page.get_by_role('slider',name='Exposure frame')
        initial=await slider.input_value()
        await page.wait_for_function('(initial)=>document.querySelector(\'input[aria-label="Exposure frame"]\').value!==initial',arg=initial)
        await page.get_by_role('button',name='Pause frames',exact=True).click()
        paused=await slider.input_value()
        await page.wait_for_timeout(1400)
        assert await slider.input_value()==paused,'Pause did not stop playback'
        await page.get_by_role('button',name='Next frame',exact=True).click()
        assert await slider.input_value()!=paused
        await page.get_by_role('checkbox',name='Invert',exact=True).check()
        await page.get_by_role('checkbox',name='Invert',exact=True).uncheck()
        await page.get_by_role('button',name='Keep',exact=True).click()
        await page.get_by_text('Saved privately.',exact=False).wait_for()
        await page.evaluate('window.scrollTo(0,0)')
        await page.screenshot(path=str(args.output/'desktop.png'),full_page=True)
        for width in [1440,1280,1210]:
            await page.set_viewport_size({'width':width,'height':1050})
            assert await page.evaluate('document.documentElement.scrollWidth<=window.innerWidth'),f'Overflow at {width}'
            if await page.locator('.site-nav').is_visible():
                bounds=await page.locator('.site-header').evaluate("e=>[...e.children].filter(c=>getComputedStyle(c).display!=='none').map(c=>{const r=c.getBoundingClientRect();return {left:r.left,right:r.right}})")
                assert all(a['right']<=b['left'] for a,b in zip(bounds,bounds[1:])),(width,bounds)
        # Real subsequent objects previously failed because SIA omitted their detector.
        for object_index in (2,3):
            await page.get_by_role('button',name='Next object',exact=True).click()
            await page.get_by_role('heading',name='Moving object?',exact=True).wait_for(timeout=180000)
            await page.get_by_role('button',name='Pause frames',exact=True).wait_for()
            assert await page.locator('img[alt^="DECam exposure"]').count()>=4
        await page.reload(wait_until='domcontentloaded')
        await page.get_by_role('button',name='Keep',exact=True).wait_for(timeout=30000)
        assert await page.get_by_role('button',name='Keep',exact=True).get_attribute('aria-pressed')=='true'
        export=page.get_by_role('link',name='Export',exact=True)
        href=await export.get_attribute('href')
        evidence=await context.request.get(args.worker_url+'/asteroids/'+OWNER+'/'+href.removeprefix('/api/asteroids/'),headers={'Authorization':'Bearer asteroid-fixture-only'})
        assert evidence.ok
        record=await evidence.json()
        assert any(t.get('review',{}).get('decision')=='keep' for t in record['result']['tracks'] if t.get('review'))
        assert record['result']['source']['sha256']
        await page.set_viewport_size({'width':390,'height':844})
        await page.screenshot(path=str(args.output/'mobile.png'),full_page=True)
        assert await page.evaluate('document.documentElement.scrollWidth<=window.innerWidth'),'Mobile overflow'
        await page.get_by_role('button',name='Open navigation',exact=True).click()
        await page.locator('.mobile-drawer a[href="/asteroids"]').click()
        await page.get_by_role('button',name='Keep',exact=True).wait_for()
        # Reduced-motion users get the same real frames with explicit playback.
        await page.emulate_media(reduced_motion='reduce')
        await page.reload(wait_until='domcontentloaded')
        await page.get_by_role('button',name='Keep',exact=True).wait_for()
        await page.get_by_role('button',name='Play frames',exact=True).wait_for()
        initial=await slider.input_value()
        await page.wait_for_timeout(1400)
        assert await slider.input_value()==initial
        await page.get_by_role('button',name='Play frames',exact=True).click()
        await page.wait_for_function('(initial)=>document.querySelector(\'input[aria-label="Exposure frame"]\').value!==initial',arg=initial)
        # Simulate a failed image service response without modifying fixture evidence.
        image_state['unavailable']=True
        await page.reload(wait_until='domcontentloaded')
        await page.get_by_text('Images unavailable.',exact=True).wait_for()
        assert await images.count()==0
        assert await page.get_by_role('button',name='Keep',exact=True).count()==0
        assert await page.get_by_role('button',name='Play frames',exact=True).count()==0
        assert 'Measured sky positions' not in await page.locator('body').inner_text()
        assert await page.get_by_role('button',name='Next object',exact=True).is_enabled()
        await page.screenshot(path=str(args.output/'unavailable.png'),full_page=True)
        image_state['unavailable']=False
        # Submit an independent pixel search through the real worker API.
        await page.reload(wait_until='domcontentloaded')
        await page.get_by_role('heading',name='Moving object?',exact=True).wait_for()
        await page.locator('details summary').click()
        await page.get_by_role('combobox',name='Asteroid source').select_option('images')
        await page.get_by_label('UTC date',exact=True).fill('2016-05-04')
        await page.get_by_label('RA (°)',exact=True).fill('205.18')
        await page.get_by_label('Dec (°)',exact=True).fill('-12.92')
        assert await page.evaluate('document.documentElement.scrollWidth<=window.innerWidth'),'Search form mobile overflow'
        await page.get_by_role('button',name='Search',exact=True).click()
        await page.get_by_text('Measured from images · candidates require confirmation',exact=True).wait_for(timeout=240000)
        await page.get_by_role('heading',name='Moving object?',exact=True).wait_for()
        assert await images.count()==5
        pixel_href=await page.get_by_role('link',name='Export',exact=True).get_attribute('href')
        pixel_export=await context.request.get(args.worker_url+'/asteroids/'+OWNER+'/'+pixel_href.removeprefix('/api/asteroids/'),headers={'Authorization':'Bearer asteroid-fixture-only'})
        pixel_record=await pixel_export.json()
        assert pixel_record['mode']=='images' and pixel_record['result']['method']=='decam-pixels-v1'
        assert len(pixel_record['result']['field_manifest']['frames'])==5
        assert len(pixel_record['result']['known_object_queries'])==5
        assert pixel_record['result']['tracks'][0]['catalog_status'] in {'catalog_match','ambiguous'}
        await page.screenshot(path=str(args.output/'pixel-search-mobile.png'),full_page=True)
        await page.goto(args.base_url+'/discover',wait_until='domcontentloaded')
        await page.locator('[aria-label="Discovery data source"]').wait_for()
        assert await page.locator('[aria-label="Discovery data source"]').get_by_text('Asteroids').count()==0
        await page.goto(args.base_url+'/asteroids',wait_until='domcontentloaded')
        await page.get_by_role('button',name='Lock',exact=True).click()
        await page.get_by_role('heading',name='Unlock asteroids',exact=True).wait_for()
        assert await images.count()==0
        assert not errors,errors
        report={'real_archive_sequence':record['dataset'],'tracks':len(record['result']['tracks']),
                'real_exposure_images':True,'complete_sequence_before_playback_and_review':True,'automatic_playback':True,'pause_and_step':True,
                'next_two_real_objects_load_and_play':True,'saved_review_survives_reload':True,'private_evidence_export':True,
                'independent_pixel_search_and_known_object_checks':True,
                'standalone_navigation_and_legacy_redirect':True,'reduced_motion':True,
                'missing_images_no_plot_or_review':True,'private_lock':True,
                'mobile_no_overflow':True,'desktop_no_overlap':True,'page_errors':errors}
        (args.output/'report.json').write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps(report,indent=2))
        await page.goto('about:blank')
        await context.unroute('**/api/**',routes)
        if inflight:await asyncio.wait_for(asyncio.gather(*inflight),30)
        await context.close();await browser.close()

asyncio.run(main())
