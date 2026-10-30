#!/usr/bin/env python3
"""Real previews while a separate tab owns science, plus personal history replay.

Prepare with prepare-asteroid-preview-fixture.py and serve its loopback worker.
All account/API calls are intercepted to that isolated worker, including when
--base-url is production. Classification statuses are explicit UI controls.
"""
import argparse,asyncio,json,time
from pathlib import Path
from urllib.parse import urlparse
from playwright.async_api import async_playwright
p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base-url',default='http://127.0.0.1:3112');p.add_argument('--output',type=Path,default=Path('output/playwright/asteroid-preview-busy'));a=p.parse_args()
assert urlparse(a.base_url).hostname in {'127.0.0.1','localhost','exoplanet.world'}
a.output.mkdir(parents=True,exist_ok=True)
f=json.loads(Path('runtime/asteroids-preview-busy-fixture.json').read_text());worker='http://127.0.0.1:8112/asteroids/'+f['owner']
headers={'Authorization':'Bearer asteroid-fixture-only','Content-Type':'application/json'}
async def main():
 async with async_playwright() as p:
  browser=await p.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True)
  context=await browser.new_context(viewport={'width':1440,'height':1000});context.set_default_timeout(120000)
  source_gets=[];analyses=[];science=[];errors=[];reviews=[]
  context.on('request',lambda r:science.append(r.url) if '/browser/python.zip' in r.url else None)
  async def routes(route):
   request=route.request;path=urlparse(request.url).path
   if path.startswith('/api/browser/runtime/'):return await route.continue_()
   if path=='/api/auth/session':return await route.fulfill(json={'user':{'id':f['owner'],'email':'fixture@example.invalid','observerCode':'TEST','aavsoProfile':None}})
   if path=='/api/discovery/access':return await route.fulfill(json={'signed_in':True,'unlocked':True})
   if path=='/api/jobs':return await route.fulfill(json={'jobs':[]})
   if path.startswith('/api/asteroids/'):
    if '/files/' in path:source_gets.append(path)
    if '/known/' in path or path.endswith('/result'):analyses.append(path)
    body=request.post_data_json if request.method=='POST' else None
    if path.endswith('/review'):
     body={**body,'observer_code':'TEST','reviewer_id':f['owner']};reviews.append(body)
    response=await context.request.fetch(worker+'/'+path.removeprefix('/api/asteroids/'),method=request.method,headers=headers,data=body,timeout=120000)
    return await route.fulfill(response=response)
   if path.startswith('/api/'):return await route.fulfill(json={})
   await route.continue_()
  await context.route('**/api/**',routes)
  other=await context.new_page();await other.goto(a.base_url+'/api/health')
  await other.evaluate("""() => {
   window.scienceHeld=false;window.foreground=new BroadcastChannel('exoplanet-foreground-work-v1');
   window.announce=()=>window.foreground.postMessage({id:'isolated-observation-control',busy:true,until:Date.now()+15000});
   window.pulse=setInterval(window.announce,250);window.announce();
   navigator.locks.request('exoplanet-background-science-v1',async()=>{window.scienceHeld=true;await new Promise(r=>window.releaseScience=r);});
  }""")
  await other.wait_for_function('window.scienceHeld')
  page=await context.new_page();page.on('pageerror',lambda e:errors.append(str(e)))
  await page.goto(a.base_url+'/asteroids',wait_until='domcontentloaded')
  await page.get_by_role('button',name='Load images',exact=True).wait_for()
  await page.get_by_role('checkbox',name='Auto search').check()
  started=time.monotonic();await page.get_by_role('button',name='Load images',exact=True).click()
  preview=page.get_by_role('region',name='Archive field preview')
  await preview.locator('img:visible').first.wait_for();first_frame=time.monotonic()-started
  await page.get_by_text('Waiting for other local analysis…',exact=True).wait_for()
  assert await page.get_by_role('button',name='Find candidates',exact=True).count()==0
  assert await page.get_by_role('button',name='Skip',exact=True).is_enabled()
  assert all(int(path.rsplit('/',1)[1])%2==0 for path in source_gets)
  assert not science and not analyses
  await page.get_by_role('button',name='Pause field frames',exact=True).wait_for()
  assert await preview.get_by_role('button',name='Yes',exact=True).is_enabled()
  assert await page.get_by_role('img',name='Detected candidate position').count()==0
  assert await other.evaluate('window.scienceHeld')
  await page.screenshot(path=str(a.output/'preview-during-reduction.png'),full_page=True)
  await page.wait_for_timeout(1700);assert not science and not analyses
  await page.get_by_role('button',name='Stop',exact=True).click()
  await page.wait_for_function("![...document.querySelectorAll('button')].some(b=>b.textContent.trim()==='Stop')")
  await page.get_by_text('History',exact=True).click()
  fields=page.get_by_role('region',name='Field history');await fields.wait_for()
  await fields.locator('button:enabled').first.click()
  await preview.locator('img:visible').first.wait_for()
  await page.get_by_role('button',name='Back to current',exact=True).wait_for()
  assert await page.get_by_role('button',name='Find candidates',exact=True).count()==0
  assert not science and not analyses
  response=await context.request.get(worker+'/jobs/'+f['job'],headers=headers);job=await response.json()
  assert job['survey']['cursor']==0 and job['survey']['searched']==0
  await page.get_by_role('button',name='Back to current',exact=True).click()
  details=page.locator('details').filter(has=page.locator('summary',has_text='History')).first
  if await details.get_attribute('open') is None:await page.get_by_text('History',exact=True).click()
  classifications=page.get_by_role('region',name='Classification history');await classifications.wait_for()
  await classifications.get_by_role('button',name='Open classification '+f['track']).click()
  await page.get_by_role('img',name='Detected candidate position').wait_for()
  assert await page.get_by_role('checkbox',name='Position',exact=True).is_checked()
  await page.get_by_role('button',name='Unsure',exact=True).click()
  await page.get_by_text('Review complete.',exact=True).wait_for()
  await page.get_by_text('History',exact=True).click()
  await page.get_by_role('region',name='Classification history').get_by_role('button',name='Open classification '+f['track']).click()
  await page.get_by_role('button',name='Undo',exact=True).wait_for()
  await page.set_viewport_size({'width':390,'height':844});assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
  await page.screenshot(path=str(a.output/'candidate-history-mobile.png'),full_page=True)
  await page.get_by_role('button',name='Undo',exact=True).click()
  await page.get_by_role('button',name='Undo',exact=True).wait_for(state='hidden')
  assert [r['decision'] for r in reviews]==['unsure','unreviewed']
  response=await context.request.get(worker+'/history',headers=headers);saved=await response.json()
  record=next(r for r in saved['reviews'] if r['track_id']==f['track'])
  assert record['review']['decision']=='unreviewed' and any(r['decision']=='unsure' for r in record['review']['history'])
  # Return to the current field. Detection must start without a second click
  # when the other tab releases science, and Skip must cancel it mid-load.
  await page.reload();await page.get_by_role('checkbox',name='Auto search').check();await page.get_by_role('button',name='Load images',exact=True).click()
  await page.get_by_text('Waiting for other local analysis…',exact=True).wait_for()
  await other.evaluate("clearInterval(window.pulse);window.foreground.postMessage({id:'isolated-observation-control',busy:false,until:0});window.releaseScience()")
  for _ in range(240):
   if science:break
   await page.wait_for_timeout(250)
  assert science,'Detection did not start automatically after the other analysis finished'
  assert not analyses,'The cancellation control must run before a result is saved'
  await other.evaluate("""() => {
   window.scienceHeld=false;
   navigator.locks.request('exoplanet-background-science-v1',async()=>{window.scienceHeld=true;await new Promise(r=>window.releaseNext=r);});
  }""")
  previous_packet=await preview.get_attribute('data-packet')
  await page.get_by_role('button',name='Skip',exact=True).click()
  await page.wait_for_function("id=>document.querySelector('[aria-label=\"Archive field preview\"]')?.dataset.packet!==id",arg=previous_packet)
  await preview.locator('img:visible').first.wait_for()
  await page.get_by_text('Waiting for other local analysis…',exact=True).wait_for()
  await page.get_by_role('button',name='Stop',exact=True).click()
  response=await context.request.get(worker+'/jobs/'+f['job'],headers=headers);skipped=await response.json()
  assert skipped['survey']['skipped']==1 and skipped['survey']['searched']==0 and not skipped.get('result')
  second=worker.replace(f['owner'],f['second_owner'])
  await context.request.post(second+'/jobs/'+f['second_job'],headers=headers,data={'action':'load','stream':True})
  for _ in range(80):
   response=await context.request.get(second+'/jobs/'+f['second_job'],headers=headers);other_job=await response.json()
   if other_job.get('device_work'):break
   await page.wait_for_timeout(250)
  assert other_job['device_work']['search']==f['packet']['search'],'Skipped field did not return to another account'
  assert not analyses and not errors,(analyses,errors)
  await other.evaluate('window.releaseNext()')
  report={'first_frame_seconds_cached_archive':round(first_frame,3),'real_frames':len(f['packet']['rows']),
   'preview_while_observation_and_science_lock_active':True,'heavy_analysis_waits':True,'no_masks_catalog_or_science_before_analysis':True,
   'history_reopens_real_images_without_analysis_or_cursor_change':True,'classification_history_revision_and_undo':True,'candidate_marker_on_by_default':True,
   'automatic_detection_after_frames_and_device_available':True,'skip_cancels_analysis_without_result':True,'skipped_field_reassigned_to_another_account':True,
   'mobile_no_overflow':True,'page_errors':errors,'fixture_only':True}
  (a.output/'report.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
  await context.close();await browser.close()
asyncio.run(main())
