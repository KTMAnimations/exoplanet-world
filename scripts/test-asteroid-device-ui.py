#!/usr/bin/env python3
"""Real-image preview first, automatic analysis, through isolated persistence."""
import argparse,asyncio,json,shutil,time
from pathlib import Path
from urllib.parse import urlparse
from playwright.async_api import async_playwright
parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--base-url',default='http://127.0.0.1:3112');parser.add_argument('--output',type=Path,default=Path('output/playwright/asteroid-device-ui'));a=parser.parse_args();a.output.mkdir(parents=True,exist_ok=True)
f=json.loads(Path('runtime/asteroids-device-fixture.json').read_text());owner=f['owner'];job=f['job'];worker='http://127.0.0.1:8112/asteroids/'+owner
headers={'Authorization':'Bearer asteroid-fixture-only','Content-Type':'application/json'}
async def main():
 async with async_playwright() as p:
  browser=await p.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True)
  context=await browser.new_context(viewport={'width':1440,'height':1100});context.set_default_timeout(120000)
  source_gets=[];known_gets=[];saves=[];errors=[];science_downloads=[];seeded=set()
  context.on('request',lambda r:science_downloads.append(r.url) if '/browser/python.zip' in r.url else None)
  async def routes(route):
   request=route.request;path=urlparse(request.url).path
   if path.startswith('/api/browser/runtime/'):return await route.continue_()
   if path=='/api/auth/session':return await route.fulfill(json={'user':{'id':owner,'email':'fixture@example.invalid','observerCode':'TEST','aavsoProfile':None}})
   if path=='/api/discovery/access':return await route.fulfill(json={'signed_in':True,'unlocked':True})
   if path=='/api/jobs':return await route.fulfill(json={'jobs':[]})
   if path=='/api/asteroids/jobs' and request.method=='GET':
    response=await context.request.get(worker+'/jobs/'+job,headers=headers);record=await response.json()
    return await route.fulfill(json={'items':[record]})
   if path.startswith('/api/asteroids/'):
    if '/files/' in path:source_gets.append(path)
    if '/known/' in path:
     known_gets.append(path)
     # Independent cached catalog receipts from the same real exposures. The
     # worker still parses, checksum-checks and reclassifies the saved result.
     identity=path.split('/device/')[1].split('/')[0]
     if identity not in seeded:
      shutil.copytree('runtime/asteroids-feed-opposition-pilot/field-001/known',Path(f['path'])/'device'/identity/'known',dirs_exist_ok=True);seeded.add(identity)
    if path.endswith('/result'):
     saves.append(request.post_data_json);assert saves[-1]['result']['execution']=='browser'
    response=await context.request.fetch(worker+'/'+path.removeprefix('/api/asteroids/'),method=request.method,headers=headers,data=request.post_data,timeout=120000)
    return await route.fulfill(response=response)
   if path.startswith('/api/'):return await route.fulfill(json={})
   await route.continue_()
  await context.route('**/api/**',routes)
  page=await context.new_page();page.on('pageerror',lambda e:errors.append(str(e)))
  await page.goto(a.base_url+'/asteroids',wait_until='domcontentloaded')
  assert (await context.request.post(worker+'/measurer',headers=headers,data={'name':'T. Est','consent':True,'observer_code':'TEST'})).ok
  await page.get_by_role('button',name='Load images',exact=True).wait_for()
  assert not source_gets and not saves
  await page.evaluate("() => { window.scienceHeld=false; navigator.locks.request('exoplanet-background-science-v1',async()=>{window.scienceHeld=true;await new Promise(r=>window.releaseScience=r);}); }")
  await page.wait_for_function('window.scienceHeld')
  started=time.monotonic();await page.get_by_role('button',name='Load images',exact=True).click()
  preview=page.get_by_role('region',name='Archive field preview')
  await preview.locator('img:visible').first.wait_for()
  first_frame_seconds=time.monotonic()-started
  await page.get_by_text('Waiting for other local analysis…',exact=True).wait_for()
  assert len(source_gets)==len(f['packet']['rows']) and all(int(path.rsplit('/',1)[1])%2==0 for path in source_gets)
  assert not known_gets and not saves and not science_downloads
  first=await preview.locator('img:visible').first.get_attribute('alt');await page.wait_for_timeout(800)
  assert await preview.locator('img:visible').first.get_attribute('alt')!=first
  await page.screenshot(path=str(a.output/'preview.png'),full_page=True)
  await page.emulate_media(reduced_motion='reduce');await page.set_viewport_size({'width':390,'height':844})
  await page.get_by_role('button',name='Play field frames',exact=True).wait_for()
  assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
  await page.screenshot(path=str(a.output/'preview-mobile.png'),full_page=True)
  # Next keeps a viewed field separate from completed scientific searches.
  previous_packet=await preview.get_attribute('data-packet')
  await page.get_by_role('button',name='Skip field',exact=True).click()
  await page.wait_for_function("id=>document.querySelector('[aria-label=\"Archive field preview\"]')?.dataset.packet!==id",arg=previous_packet)
  await page.get_by_text('Waiting for other local analysis…',exact=True).wait_for()
  response=await context.request.get(worker+'/jobs/'+job,headers=headers);viewed=await response.json()
  assert viewed['survey']['cursor']==1 and viewed['survey']['searched']==0 and viewed['survey']['skipped']==1
  assert len(source_gets)==len(f['packet']['rows'])  # The same real pixels in this navigation control use the device cache.
  assert not known_gets and not saves
  await page.set_viewport_size({'width':1440,'height':1100})
  await page.evaluate('window.releaseScience()')
  await page.wait_for_function("()=>document.body.textContent.includes('No unmatched candidates.')||[...document.querySelectorAll('[role=alert]')].some(e=>e.textContent.trim())",timeout=600000)
  alerts=[text for text in await page.get_by_role('alert').all_text_contents() if text.strip()]
  if alerts:
   await page.screenshot(path=str(a.output/'failure.png'),full_page=True)
   raise AssertionError(alerts)
  await page.get_by_text('No unmatched candidates.',exact=True).wait_for(timeout=600000)
  assert len(saves)==1 and len(source_gets)==len(f['packet']['files'])
  assert len(known_gets)==len(f['packet']['rows'])
  assert all(t['catalog_status']=='ambiguous' for t in saves[0]['result']['tracks'])
  response=await context.request.get(worker+'/jobs/'+job,headers=headers);saved=await response.json()
  assert saved['result']['execution']=='browser' and not saved['device_work']
  assert saved['survey']['searched']==1 and saved['survey']['unchecked']==2 and saved['survey']['skipped']==1
  assert await page.get_by_role('button',name='Yes',exact=True).count()==0
  assert not errors,errors
  await page.screenshot(path=str(a.output/'complete.png'),full_page=True)
  report={'first_frame_seconds_cached_archive':round(first_frame_seconds,3),'real_source_frames':len(f['packet']['rows']),
   'preview_without_detection_masks_or_catalog':True,'preview_autoplay':True,'reduced_motion_and_mobile':True,
   'next_does_not_count_as_negative_analysis':True,'device_cache_reused':True,'real_source_files':len(source_gets),
   'saved_device_results':len(saves),'catalog_uncertain_excluded':True,'no_server_detector_fixture':True,'page_errors':errors}
  (a.output/'report.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
  await context.close();await browser.close()
asyncio.run(main())
