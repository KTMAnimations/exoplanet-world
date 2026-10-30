#!/usr/bin/env python3
"""Human review regression against real 2020 DECam evidence in a loopback fixture.

All account/data APIs are intercepted even when testing the production frontend.
Never creates classifications in the actual user's account.
"""
import argparse,asyncio,json,time
from pathlib import Path
from urllib.parse import urlparse
from playwright.async_api import async_playwright
p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base-url',default='http://127.0.0.1:3112');p.add_argument('--output',type=Path,default=Path('output/playwright/asteroid-human'));a=p.parse_args()
assert urlparse(a.base_url).hostname in {'127.0.0.1','localhost','exoplanet.world'}
f=json.loads(Path('runtime/asteroids-human-fixture.json').read_text());root=Path(f['path']);a.output.mkdir(parents=True,exist_ok=True)
worker='http://127.0.0.1:8112/asteroids/'+f['owner'];headers={'Authorization':'Bearer asteroid-fixture-only','Content-Type':'application/json'}
async def main():
 async with async_playwright() as p:
  browser=await p.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True)
  context=await browser.new_context(viewport={'width':1440,'height':1000});context.set_default_timeout(120000)
  errors=[];workers=[];requests=[];saved=[]
  async def route(r):
   req=r.request;path=urlparse(req.url).path;requests.append(path)
   if path.startswith('/api/browser/runtime/'):return await r.continue_()
   if path=='/api/auth/session':return await r.fulfill(json={'user':{'id':f['owner'],'email':'fixture@example.invalid','observerCode':'TEST','aavsoProfile':None}})
   if path=='/api/discovery/access':return await r.fulfill(json={'signed_in':True,'unlocked':True})
   if path=='/api/jobs':return await r.fulfill(json={'jobs':[]})
   if path.startswith('/api/asteroids/'):
    body=req.post_data_json if req.method=='POST' else None
    if path.endswith('/flags'):body={**body,'observer_code':'TEST','reviewer_id':f['owner']}
    if '/known/' in path:
     row=path.split('/')[-1];return await r.fulfill(json=json.loads((root/'device'/f['packet']/f'known-{row}.json').read_text()))
    response=await context.request.fetch(worker+'/'+path.removeprefix('/api/asteroids/'),method=req.method,headers=headers,data=body,timeout=120000)
    if path.endswith('/result'):
     assert response.ok,await response.text()
     saved.append(await response.json())
    return await r.fulfill(response=response)
   if path.startswith('/api/'):return await r.fulfill(json={})
   await r.continue_()
  await context.route('**/api/**',route)
  page=await context.new_page();page.on('pageerror',lambda error:errors.append(str(error)));page.on('worker',lambda w:workers.append(w.url))
  await page.goto(a.base_url+'/asteroids',wait_until='domcontentloaded')
  assert not await page.get_by_role('checkbox',name='Auto search').is_checked()
  await page.get_by_text('History',exact=True).click()
  field=page.get_by_role('button',name='2020-10-21 · 352.895°, -2.443°',exact=True)
  await field.wait_for();started=time.monotonic();await field.click()
  region=page.get_by_role('region',name='Archive field preview');images=region.locator('img')
  await images.first.wait_for();first=time.monotonic()-started
  await region.get_by_role('button',name='Yes',exact=True).wait_for();await page.wait_for_function("document.querySelector('[aria-label=\"Archive field preview\"] button') && [...document.querySelectorAll('[aria-label=\"Archive field preview\"] button')].some(b=>b.textContent==='Yes'&&!b.disabled)")
  all_frames=time.monotonic()-started
  print(f"Viewer: first={first:.3f}s all={all_frames:.3f}s workers={len(workers)}",flush=True)
  assert len(workers)==0,'Viewing started a science worker'
  assert not any('/sources/' in q or '/known/' in q for q in requests),'Viewing fetched analysis inputs'
  assert not await page.get_by_text('This field reservation expired. Load another field.',exact=True).count()
  assert await region.get_by_role('img',name='Measured motion position').count()>=1
  async def blink():
   return await page.evaluate("""()=>new Promise(resolve=>{const box=document.querySelector('[aria-label="Archive field preview"]');let last='',times=[];const timer=setInterval(()=>{const img=[...box.querySelectorAll('img')].find(i=>i.style.visibility==='visible');if(img&&img.alt!==last){last=img.alt;times.push(performance.now());if(times.length===4){clearInterval(timer);resolve(times.slice(1).map((t,i)=>t-times[i]));}}},20);})""")
  fast=await blink();await region.get_by_role('button',name='Slow',exact=True).click();slow=await blink()
  assert sum(slow)/len(slow)>2*sum(fast)/len(fast),(fast,slow)
  await region.get_by_role('button',name='Fast',exact=True).click()
  async def mark_and_send(offset=0):
   await region.get_by_role('button',name='Yes',exact=True).click()
   box=region.get_by_role('group');bounds=await box.bounding_box()
   for mark in f['marks']:
    await box.click(position={'x':bounds['width']*(mark['x']+offset),'y':bounds['height']*mark['y']})
   async with page.expect_response(lambda response:response.url.endswith('/flags') and response.request.method=='POST') as response:
    await region.get_by_role('button',name='Send for analysis',exact=True).click()
   return await (await response.value).json()
  await mark_and_send()
  panel=page.get_by_role('region',name='My findings');await panel.get_by_text('Motion measured · catalog match uncertain',exact=False).wait_for()
  assert await panel.get_by_text('Yes · TEST',exact=True).count()==1
  assert len(workers)==0,'Saved astrometry was recomputed unnecessarily'
  await page.reload(wait_until='domcontentloaded');await page.get_by_role('button',name='My findings · 1',exact=True).click()
  await panel.get_by_text('Motion measured · catalog match uncertain',exact=False).wait_for()
  await panel.get_by_role('button',name='Undo',exact=True).click();await panel.get_by_text('Undone · TEST',exact=True).wait_for()
  await panel.get_by_role('button',name='2020-10-21 · 352.895°, -2.443°',exact=True).click()
  await region.get_by_role('button',name='Yes',exact=True).wait_for()
  await page.wait_for_function("[...document.querySelectorAll('[aria-label=\"Archive field preview\"] button')].some(b=>b.textContent==='Yes'&&!b.disabled)")
  # Remove only this isolated fixture's cached detector result to exercise new
  # human-guided astrometry, including sources that automatic association missed.
  result=root/'fields'/'0000'/'result.json';result.rename(result.with_suffix('.control-backup'))
  second=await mark_and_send(.002)
  assert second["state"]=="pending",second["state"]
  await panel.get_by_role('button',name='2020-10-21 · 352.895°, -2.443°',exact=True).first.click()
  await region.get_by_role('button',name='Yes',exact=True).wait_for()
  await page.wait_for_function("[...document.querySelectorAll('[aria-label=\"Archive field preview\"] button')].some(b=>b.textContent==='Yes'&&!b.disabled)")
  await page.get_by_role('button',name='My findings · 2',exact=True).click()
  for i in range(1200):
   if saved:break
   alerts=await page.get_by_role('alert').all_text_contents();assert not any(alerts),alerts
   if i and i%120==0:print('Analysis: '+str(await page.get_by_role('status').all_text_contents()),flush=True)
   await page.wait_for_timeout(250)
  assert saved and saved[-1]['state']=='ready',saved
  assert len(saved[-1]['result']['track']['observations'])>=4
  assert saved[-1]['result']['track']['catalog_status']=='ambiguous'
  assert saved[-1]['observer_code']=='TEST' and saved[-1]['execution']=='browser'
  await panel.get_by_text('Motion measured · catalog match uncertain',exact=False).wait_for()
  await page.screenshot(path=str(a.output/'findings.png'),full_page=True)
  await panel.get_by_role('button',name='2020-10-21 · 352.895°, -2.443°',exact=True).last.click()
  await page.wait_for_function("[...document.querySelectorAll('button')].some(b=>b.textContent==='Yes'&&!b.disabled)")
  await page.screenshot(path=str(a.output/'field-review.png'),full_page=True)
  await page.set_viewport_size({'width':390,'height':844})
  assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
  await page.screenshot(path=str(a.output/'field-review-mobile.png'),full_page=True)
  assert not errors,errors
  report={'first_frame_seconds':round(first,3),'all_eight_frames_seconds':round(all_frames,3),'viewer_science_workers':0,'fast_blink_ms':fast,'slow_blink_ms':slow,'expired_field_flaggable':True,'saved_astrometry_reused':True,'flags_survive_reload_and_undo':True,'browser_guided_positions':len(saved[-1]['result']['track']['observations']),'catalog_uncertainty_preserved':True,'observer_code':'TEST','page_errors':errors,'fixture_only':True}
  (a.output/'report.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
  await context.close();await browser.close()
asyncio.run(main())
