#!/usr/bin/env python3
"""Two real DECam fields run without Next, while a saved UI-control candidate stays open.

Uses prepare-asteroid-preview-fixture.py and its loopback-only worker. The known
2016 image sequence is an explicit private UI control, never a discovery claim.
All account APIs are intercepted, even with --base-url https://exoplanet.world.
"""
import argparse,asyncio,json,shutil,time
from pathlib import Path
from urllib.parse import urlparse
from playwright.async_api import async_playwright
p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base-url',default='http://127.0.0.1:3112');p.add_argument('--output',type=Path,default=Path('output/playwright/asteroid-continuous'));a=p.parse_args()
assert urlparse(a.base_url).hostname in {'127.0.0.1','localhost','exoplanet.world'}
a.output.mkdir(parents=True,exist_ok=True)
f=json.loads(Path('runtime/asteroids-preview-busy-fixture.json').read_text());root=Path(f['path'])
control=json.loads((root.parent/f['review_job']/'result.json').read_text())['tracks'][0]
shutil.copytree(root.parent/f['review_job']/control['id'],root/control['id'],dirs_exist_ok=True)
assert not (root/'result.json').exists(),'Prepare a fresh fixture before this test'
(root/'result.json').write_text(json.dumps({'tracks':[control],'fields':[],'detections':0,'source':{},'coordinate_frame':'ICRS','time_scale':'UTC','observatory':{'mpc_code':'W84'},'scope':'Isolated saved-candidate UI control, not a new discovery.'}))
worker='http://127.0.0.1:8112/asteroids/'+f['owner'];headers={'Authorization':'Bearer asteroid-fixture-only','Content-Type':'application/json'}
async def main():
 async with async_playwright() as p:
  browser=await p.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True)
  context=await browser.new_context(viewport={'width':1440,'height':1000});context.set_default_timeout(120000)
  saves=[];errors=[];votes=[];loads=[];seeded=set();second_gate=asyncio.Event();finished=asyncio.Event()
  async def routes(route):
   request=route.request;path=urlparse(request.url).path
   if path.startswith('/api/browser/runtime/'):return await route.continue_()
   if path=='/api/auth/session':return await route.fulfill(json={'user':{'id':f['owner'],'email':'fixture@example.invalid','observerCode':'TEST','aavsoProfile':None}})
   if path=='/api/discovery/access':return await route.fulfill(json={'signed_in':True,'unlocked':True})
   if path=='/api/jobs':return await route.fulfill(json={'jobs':[]})
   if path.startswith('/api/asteroids/'):
    body=request.post_data_json if request.method=='POST' else None
    if body and body.get('action')=='load':
     loads.append(body);assert body.get('discovery') is True
     if len(saves)>=2:
      await finished.wait()
      return await route.abort()
    if path.endswith('/review'):votes.append(body)
    if '/device/' in path and ('/known/' in path or '/sources/' in path):
     identity=path.split('/device/')[1].split('/')[0];packet=json.loads((root/'device'/identity/'packet.json').read_text());index=packet['target']['index']
     if index==1 and '/sources/' in path:await second_gate.wait()
     if '/known/' in path and identity not in seeded:
      shutil.copytree(Path('runtime/asteroids-feed-opposition-pilot')/f'field-{index+1:03d}'/'known',root/'device'/identity/'known',dirs_exist_ok=True);seeded.add(identity)
    response=await context.request.fetch(worker+'/'+path.removeprefix('/api/asteroids/'),method=request.method,headers=headers,data=body,timeout=120000)
    if path.endswith('/result'):
     assert response.ok,await response.text()
     saves.append(body)
    return await route.fulfill(response=response)
   if path.startswith('/api/'):return await route.fulfill(json={})
   await route.continue_()
  await context.route('**/api/**',routes)
  page=await context.new_page();page.on('pageerror',lambda error:errors.append(str(error)))
  await page.add_init_script("""
   window.asteroidWakeRequests=0;window.asteroidWakeLocks=0;
   if(navigator.wakeLock){
    const original=navigator.wakeLock.request.bind(navigator.wakeLock);
    navigator.wakeLock.request=async(...args)=>{
     window.asteroidWakeRequests++;
     const lock=await original(...args);window.asteroidWakeLocks++;
     lock.addEventListener('release',()=>window.asteroidWakeLocks--);return lock;
    };
   }
  """)
  await page.goto(a.base_url+'/asteroids',wait_until='domcontentloaded')
  await page.get_by_role('checkbox',name='Auto search').check()
  await page.get_by_role('button',name='Load images',exact=True).click()
  await page.get_by_role('region',name='Archive field preview').locator('img:visible').first.wait_for()
  started=time.monotonic()
  for attempt in range(1200):
   if saves:break
   alerts=await page.get_by_role('alert').all_text_contents()
   assert not any(alerts),alerts
   if attempt and attempt%120==0:print('First field: '+str(await page.get_by_role('status').all_text_contents()),flush=True)
   await page.wait_for_timeout(250)
  assert len(saves)==1,'The first real field did not finish'
  await page.get_by_role('button',name='Candidates · 1',exact=True).click()
  await page.get_by_role('img',name='Detected candidate position').wait_for()
  assert await page.get_by_role('region',name='Archive field preview').count()==0
  second_gate.set()
  for attempt in range(1200):
   if len(saves)==2:break
   alerts=await page.get_by_role('alert').all_text_contents()
   assert not any(alerts),alerts
   if attempt and attempt%120==0:print('Next field: '+str(await page.get_by_role('status').all_text_contents()),flush=True)
   await page.wait_for_timeout(250)
  assert len(saves)==2,'Continuous processing stalled while the candidate view was open'
  await page.get_by_role('button',name='Stop',exact=True).click();finished.set()
  await page.get_by_role('button',name='Stop',exact=True).wait_for(state='hidden')
  await page.wait_for_function('window.asteroidWakeLocks===0')
  wake=await page.evaluate('({supported:!!navigator.wakeLock,requests:window.asteroidWakeRequests})')
  assert not wake['supported'] or wake['requests']>0
  response=await context.request.get(worker+'/jobs/'+f['job'],headers=headers);job=await response.json()
  assert job['survey']['searched']==2 and job['survey']['cursor']==2 and job['survey'].get('skipped',0)==0
  assert not job['device_work'] and len(job['result']['fields'])==2
  saved=next(t for t in job['result']['tracks'] if t['id']==control['id'])
  assert saved['images']['state']=='ready' and not saved.get('review')
  assert not votes and not errors,(votes,errors)
  assert all(s['result']['execution']=='browser' for s in saves)
  await page.screenshot(path=str(a.output/'saved-candidate-after-two-fields.png'),full_page=True)
  report={'fields_completed_without_next':2,'seconds_after_first_preview':round(time.monotonic()-started,2),'candidate_retained_during_continuous_search':True,'processing_continues_while_candidate_view_is_open':True,'automatic_classifications':len(votes),'stop_ends_allocation':True,'wake_lock':wake,'wake_lock_released_on_stop':True,'real_device_computed_results':len(saves),'candidate_is_isolated_ui_control':True,'page_errors':errors,'fixture_only':True}
  (a.output/'report.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
  await context.close();await browser.close()
asyncio.run(main())
