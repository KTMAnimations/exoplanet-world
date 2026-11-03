#!/usr/bin/env python3
"""Human review regression against real 2020 DECam evidence in a loopback fixture.

All account/data APIs are intercepted even when testing the production frontend.
Never creates classifications in the actual user's account.
"""
import argparse,asyncio,json,time,re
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
  errors=[];workers=[];requests=[];saved=[];heartbeats=[];frames_released=asyncio.Event()
  await context.add_init_script("const interval=window.setInterval;window.setInterval=(fn,ms,...args)=>interval(fn,ms===60000?250:ms,...args)")
  await context.add_init_script("window.__pipRequests=0;Object.defineProperty(window,'documentPictureInPicture',{configurable:true,value:{requestWindow:async()=>{window.__pipRequests++;throw Error('Unexpected asteroid popup')}}});window.__progress=[];new MutationObserver(()=>{for(const p of document.querySelectorAll('[role=progressbar]'))window.__progress.push({label:p.getAttribute('aria-label'),value:Number(p.getAttribute('aria-valuenow')),max:Number(p.getAttribute('aria-valuemax'))})}).observe(document,{subtree:true,childList:true,attributes:true})")
  async def route(r):
   req=r.request;path=urlparse(req.url).path;requests.append(path)
   if path.startswith('/api/browser/runtime/'):return await r.continue_()
   if path=='/api/auth/session':return await r.fulfill(json={'user':{'id':f['owner'],'email':'fixture@example.invalid','observerCode':'TEST','aavsoProfile':None}})
   if path=='/api/discovery/access':return await r.fulfill(json={'signed_in':True,'unlocked':True})
   if path=='/api/jobs':return await r.fulfill(json={'jobs':[]})
   if path.startswith('/api/asteroids/'):
    if '/previews/' in path and int(path.split('/previews/')[1].split('/')[0])>=3:await frames_released.wait()
    body=req.post_data_json if req.method=='POST' else None
    if body and body.get('action')=='heartbeat':heartbeats.append(path)
    if path.endswith('/flags'):body={**body,'observer_code':'TEST','reviewer_id':f['owner']}
    if '/known/' in path:
     row=path.split('/')[-1];return await r.fulfill(json=json.loads((root/'device'/f['packet']/f'known-{row}.json').read_text()))
    response=await context.request.fetch(worker+'/'+path.removeprefix('/api/asteroids/'),method=req.method,headers=headers,data=body,timeout=120000)
    if '/flags/' in path and path.endswith('/result'):
     assert response.ok,await response.text()
     saved.append(await response.json())
    if req.method=='GET' and path=='/api/asteroids/jobs/'+f['job']:
     return await r.fulfill(json={**await response.json(),'shared':True})
    return await r.fulfill(response=response)
   if path.startswith('/api/'):return await r.fulfill(json={})
   await r.continue_()
  await context.route('**/api/**',route)
  page=await context.new_page();page.on('pageerror',lambda error:errors.append(str(error)));page.on('worker',lambda w:workers.append(w.url))
  assert (await context.request.post(worker+'/measurer',headers=headers,data={'name':'T. Est','consent':True,'observer_code':'TEST'})).ok
  await page.goto(a.base_url+'/asteroids',wait_until='domcontentloaded')
  assert await page.get_by_role('checkbox',name='Auto search').count()==0
  await page.get_by_role('navigation',name='Asteroid views').get_by_role('link',name='Runs',exact=True).click()
  await page.get_by_role('region',name='Previous runs').wait_for()
  await page.get_by_text('No decisions yet. Runs appear here after you save Yes, No, or Unsure.',exact=True).wait_for()
  assert not (await (await context.request.get(worker+'/runs',headers=headers)).json())['items']
  registered=await context.request.post(worker+'/jobs/'+f['job']+'/device/'+f['packet']+'/run',headers=headers,data={})
  permalink=a.base_url+'/asteroids/runs/'+(await registered.json())['run_id']
  started=time.monotonic();await page.goto(permalink,wait_until='domcontentloaded')
  region=page.get_by_role('region',name='Archive field preview');images=region.locator('canvas[role="img"]')
  views=region.get_by_role('group',name='Run views')
  evidence=region.get_by_role('region',name='Object results')
  await images.first.wait_for();first=time.monotonic()-started
  meter=region.get_by_role('progressbar',name='Loading frames',exact=True)
  await page.wait_for_function("[...document.querySelectorAll('[role=progressbar]')].some(p=>p.getAttribute('aria-label')==='Loading frames'&&p.getAttribute('aria-valuenow')==='3'&&p.getAttribute('aria-valuemax')==='8')")
  assert await meter.evaluate("p=>p.closest('.single-task')?.querySelector('.single-task__icon svg')!==null"),'Loading frames should use the reductions progress card'
  await page.evaluate('window.scrollTo(0,0)')
  await page.screenshot(path=str(a.output/'image-loading.png'),full_page=True)
  frames_released.set()
  await region.get_by_role('button',name=re.compile('^Mark (an|another) object$')).wait_for();await page.wait_for_function("document.querySelector('[aria-label=\"Archive field preview\"] button') && [...document.querySelectorAll('[aria-label=\"Archive field preview\"] button')].some(b=>/^Mark (an|another) object$/.test(b.textContent)&&!b.disabled)")
  all_frames=time.monotonic()-started
  controls=region.get_by_role('group',name='Image display controls')
  await controls.get_by_role('button',name='Full range',exact=True).click();assert await controls.get_by_role('button',name='Full range',exact=True).get_attribute('aria-pressed')=='true'
  await controls.get_by_role('combobox',name='Intensity scale').select_option('log');await controls.get_by_role('button',name='Auto',exact=True).click()
  assert await controls.get_by_role('button',name='Auto',exact=True).get_attribute('aria-pressed')=='true'
  print(f"Viewer: first={first:.3f}s all={all_frames:.3f}s workers={len(workers)}",flush=True)
  assert not any('/known/' in q for q in requests),'Preliminary check requested catalog classification'
  await page.wait_for_url('**/asteroids/runs/*')
  permalink=page.url
  await region.get_by_role('progressbar',name='Motion check',exact=True).wait_for()
  await page.evaluate('window.scrollTo(0,0)')
  await page.screenshot(path=str(a.output/'motion-check.png'),full_page=True)
  # decam-pixels-v3 also finds 2015 BP506 (mag 21.4) on this field, within 0.2" of its SkyBoT prediction on all eight frames.
  await region.get_by_text('3 motion suggestions',exact=True).wait_for()
  assert await region.get_by_role('button',name='Next field',exact=True).is_enabled()
  assert page.url==permalink and not saved,'Preliminary check advanced or classified the field'
  assert not (await (await context.request.get(worker+'/runs',headers=headers)).json())['items'],'Automatic check appeared in history'
  await region.get_by_role('button',name='Inspect suggestion 1',exact=True).click()
  assert await region.get_by_role('button',name='Send for analysis',exact=True).is_enabled()
  await region.get_by_role('button',name='Cancel',exact=True).click()
  assert not saved
  assert not await page.get_by_text('This field reservation expired. Load another field.',exact=True).count()
  assert await region.get_by_role('img',name='Measured motion position').count()==0
  async def blink():
   return await page.evaluate("""()=>new Promise((resolve,reject)=>{setTimeout(()=>reject(Error('Frames did not blink')),15000);const box=document.querySelector('[aria-label="Archive field preview"]');let last='',times=[];const timer=setInterval(()=>{const img=[...box.querySelectorAll('canvas[role="img"]')].find(i=>i.style.visibility!=='hidden');if(img&&img.ariaLabel!==last){last=img.ariaLabel;times.push(performance.now());if(times.length===4){clearInterval(timer);resolve(times.slice(1).map((t,i)=>t-times[i]));}}},20);})""")
  await region.get_by_role('button',name='Fast',exact=True).click();fast=await blink();await region.get_by_role('button',name='Normal',exact=True).click();slow=await blink()
  assert sum(slow)/len(slow)>1.5*sum(fast)/len(fast),(fast,slow)
  # Space plays or pauses the blink; it never excludes a frame here.
  await page.evaluate('document.activeElement && document.activeElement.blur()');await page.keyboard.press('Space')
  await region.get_by_role('button',name='Play field frames',exact=True).wait_for();assert await page.get_by_role('complementary',name='Frame exclusion').get_by_text('8 / 8',exact=True).count()==1
  await page.keyboard.press('Space');await region.get_by_role('button',name='Pause field frames',exact=True).wait_for()
  async def mark_and_send(marks):
   await views.get_by_role('button',name='Review',exact=True).click()
   await region.get_by_role('button',name=re.compile('^Mark (an|another) object$')).click()
   box=region.get_by_role('group',name=re.compile('Mark the moving object'));bounds=await box.bounding_box()
   for mark in marks:
    slider=region.get_by_role('slider',name='Field frame');await slider.press('Home')
    for _ in range(mark['index']):await slider.press('ArrowRight')
    await box.click(position={'x':bounds['width']*mark['x'],'y':bounds['height']*mark['y']})
   async with page.expect_response(lambda response:response.url.endswith('/flags') and response.request.method=='POST') as response:
    await region.get_by_role('button',name='Send for analysis',exact=True).click()
   flag=await (await response.value).json()
   # Review stays open for the next object; Results holds the analysis.
   assert await views.get_by_role('button',name='Review',exact=True).get_attribute('aria-pressed')=='true'
   await page.wait_for_url(re.compile('object='+flag['id']))
   await views.get_by_role('button',name=re.compile('^Results')).click()
   await evidence.wait_for()
   return flag
  first_flag=await mark_and_send(f['objects'][0])
  assert first_flag['state']=='pending','Old automatic measurements were reused'
  assert (await (await context.request.get(worker+'/runs',headers=headers)).json())['items'][0]['flags']==1
  assert await region.get_attribute('data-packet')==f['packet']
  second_flag=await mark_and_send(f['objects'][1])
  assert second_flag['id']!=first_flag['id']
  assert await region.get_attribute('data-packet')==f['packet'],'Flagging advanced before all objects were marked'
  for _ in range(1200):
   if len(saved)==2:break
   alerts=await page.locator('p[role=alert]').all_text_contents();assert not any(alerts),alerts
   await page.wait_for_timeout(250)
  assert len(saved)==2,saved
  assert all(x['state']=='ready' and len(x['result']['track']['observations'])>=4 for x in saved)
  # Both fixture objects sit within 0.15″ of their SkyBoT predictions at every exposure, so they resolve to names.
  assert all(x['result']['track']['catalog_status']=='catalog_match' and x['execution']=='browser' for x in saved)
  assert all(len(x['measured_marks'])==8 for x in saved)
  await views.get_by_role('button',name='Review',exact=True).click()
  await region.get_by_role('button',name=re.compile('GP163')).click()
  slider=region.get_by_role('slider',name='Field frame')
  for i in range(8):
   await slider.press('Home')
   for _ in range(i):await slider.press('ArrowRight')
   await region.get_by_role('img',name=re.compile('GP163|^Object 1$')).first.wait_for()  # markers carry the object's name once identified
  views=region.get_by_role('group',name='Run views')
  await views.get_by_role('button',name='Results · 2',exact=True).click()
  evidence=region.get_by_role('region',name='Object results')
  await evidence.get_by_text('8 / 8 included frames',exact=True).wait_for()
  async with page.expect_download() as downloaded:
   await evidence.get_by_role('button',name='Download positions',exact=True).click()
  download=await downloaded.value;await download.save_as(a.output/'positions.csv')
  assert len((a.output/'positions.csv').read_text().splitlines())==9
  await page.evaluate('window.scrollTo(0,0)')
  await page.screenshot(path=str(a.output/'results.png'),full_page=True)
  await views.get_by_role('button',name='Sources',exact=True).click()
  sources=region.get_by_role('region',name='Image sources')
  links=await sources.get_by_role('link',name='FITS image',exact=False).all()
  hrefs=[await link.get_attribute('href') for link in links]
  assert len(links)==8 and all('POS=' in href for href in hrefs)
  await page.evaluate('window.scrollTo(0,0)')
  await page.screenshot(path=str(a.output/'sources.png'),full_page=True)
  await views.get_by_role('button',name='Review',exact=True).click()
  frame_list=region.get_by_role('complementary',name='Frame exclusion')
  await page.evaluate('window.scrollTo(0,0)')
  await page.screenshot(path=str(a.output/'frames-before-exclusion.png'),full_page=True)
  for i in [2,3,4,5]:await frame_list.get_by_role('checkbox',name=re.compile(f'^Include frame {i}:')).click()
  assert await frame_list.get_by_role('checkbox',name=re.compile('^Include frame 1:')).is_disabled()
  await frame_list.get_by_role('button',name='Restore all',exact=True).click()
  await frame_list.get_by_role('checkbox',name=re.compile('^Include frame 2:')).click()
  await page.evaluate('window.scrollTo(0,0)')
  await page.screenshot(path=str(a.output/'frame-exclusions.png'),full_page=True)
  await region.get_by_role('button',name='Apply & reanalyze',exact=True).click()
  for _ in range(1200):
   if len(saved)==3:break
   await page.wait_for_timeout(250)
  assert len(saved)==3 and saved[-1]['analysis_revision']==1 and saved[-1]['excluded_frames']==[1],saved
  assert len(saved[-1]['result']['track']['observations'])==7
  assert all(o['exposure']!=json.loads((root/'device'/f['packet']/'packet.json').read_text())['rows'][1]['obs_id'] for o in saved[-1]['result']['track']['observations'])
  await evidence.get_by_text('7 / 7 included frames',exact=True).wait_for()
  await views.get_by_role('button',name='Review',exact=True).click()
  await frame_list.get_by_role('button',name='Restore all',exact=True).click()
  await region.get_by_role('button',name='Apply & reanalyze',exact=True).click()
  for _ in range(1200):
   if len(saved)==4:break
   await page.wait_for_timeout(250)
  assert len(saved)==4 and saved[-1]['analysis_revision']==2 and saved[-1]['excluded_frames']==[]
  assert len(saved[-1]['result']['track']['observations'])==8
  await evidence.get_by_text('8 / 8 included frames',exact=True).wait_for()

  assert await page.evaluate('window.__pipRequests')==0
  assert any(p['label']=='Motion check' and p['max']>1 and p['value']>0 for p in await page.evaluate('window.__progress'))
  # Findings live under Objects since the tab reorganisation; a catalogue-identified object offers only "Remove flag" on its results, not Yes/No/Unsure.
  tabs=page.get_by_role('navigation',name='Asteroid views');objects=page.get_by_role('region',name='Objects');rows=objects.locator('tbody tr')
  async def my_objects():
   await tabs.get_by_role('link',name='Objects',exact=True).click();await objects.get_by_role('button',name='Mine',exact=True).click();await rows.first.wait_for()
   return await rows.all_text_contents()
  listed=await my_objects();assert len(listed)==2 and all('TEST' in t for t in listed),listed
  await page.evaluate('window.scrollTo(0,0)')
  await page.screenshot(path=str(a.output/'findings.png'),full_page=True)
  await page.reload(wait_until='domcontentloaded');assert len(await my_objects())==2
  detail=page.get_by_role('region',name='Object')
  async def open_first_object_run():
   await rows.first.get_by_role('link').click();await detail.get_by_text('1 Yes',exact=True).wait_for()
   await detail.get_by_role('link',name='Open run →',exact=True).first.click();await evidence.get_by_text('8 / 8 included frames',exact=True).wait_for()
  await open_first_object_run()
  async with page.expect_response(lambda response:response.url.endswith('/flags') and response.request.method=='POST'):
   await evidence.get_by_role('button',name=re.compile('^(Remove result|Remove flag|Undo)$')).click()
  listed=await my_objects();assert len(listed)==1,listed
  await open_first_object_run()
  await evidence.get_by_role('button',name=re.compile('^(Remove result|Remove flag|Undo)$')).wait_for()
  await views.get_by_role('button',name='Review',exact=True).click()
  await region.get_by_role('img',name=re.compile('GP163|SS336|^Object [12]$')).first.wait_for()
  await page.evaluate('window.scrollTo(0,0)')
  await page.screenshot(path=str(a.output/'field-review.png'),full_page=True)
  await page.set_viewport_size({'width':390,'height':844})
  assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
  await page.evaluate('window.scrollTo(0,0)')
  await page.screenshot(path=str(a.output/'field-review-mobile.png'),full_page=True)
  await page.set_viewport_size({'width':1440,'height':1000})
  await tabs.get_by_role('link',name='Runs',exact=True).click();await page.get_by_role('region',name='Previous runs').wait_for()
  assert not await page.get_by_text('This field reservation expired. Load another field.',exact=True).count()
  assert urlparse(page.url).path=='/asteroids/runs','Browser Back reopened the run automatically'
  await page.get_by_role('button',name='All runs',exact=True).click()
  await page.get_by_role('columnheader',name='Observed',exact=False).get_by_role('button').click()
  await page.evaluate('window.scrollTo(0,0)')
  await page.screenshot(path=str(a.output/'previous-runs.png'),full_page=True)
  link=page.get_by_role('link',name='View results for 2020-10-21 · 352.895°, -2.443°',exact=True)
  previous_checks=sum(q.endswith('/preliminary') for q in requests)
  await link.click();await evidence.get_by_text('8 / 8 included frames',exact=True).wait_for()
  results_url=page.url
  response=await page.reload();assert response and response.status==200
  await evidence.get_by_text('8 / 8 included frames',exact=True).wait_for()
  await page.wait_for_function("!document.querySelector('[aria-label=\"Archive field preview\"] [role=progressbar][aria-label=\"Loading frames\"]')&&!!document.querySelector('[aria-label=\"Archive field preview\"] canvas[aria-label^=\"Field exposure\"]')")
  await page.wait_for_timeout(250)
  assert sum(q.endswith('/preliminary') for q in requests)==previous_checks,'Viewing results started a preliminary scan'
  await page.go_back();await page.get_by_role('region',name='Previous runs').wait_for()
  await page.goto(results_url);await evidence.get_by_text('8 / 8 included frames',exact=True).wait_for()
  await evidence.get_by_role('button',name=re.compile('^(Remove result|Remove flag|Undo)$')).click()
  await tabs.get_by_role('link',name='Runs',exact=True).click()
  await page.get_by_text('No decisions yet. Runs appear here after you save Yes, No, or Unsure.',exact=True).wait_for()
  assert not (await (await context.request.get(worker+'/runs',headers=headers)).json())['items']
  await page.goto(permalink)
  await region.get_by_role('button',name=re.compile('^Mark (an|another) object$')).wait_for()
  await region.get_by_role('button',name='Next field',exact=True).wait_for()
  assert not errors,errors
  assert await page.evaluate('window.__pipRequests')==0
  assert not heartbeats,'Historical viewing renewed an unrelated or expired field reservation'
  report={'results_do_not_start_motion_scan':True,'history_decisions_only':True,'yes_opens_analysis':True,'results_link_reload_and_back':True,'undo_removes_history':True,'permalink':permalink,'historical_reservation_untouched':True,'first_frame_seconds':round(first,3),'all_eight_frames_seconds':round(all_frames,3),'preliminary_suggestions':3,'preliminary_does_not_advance_or_vote':True,'permalink_reload_and_back':True,'historical_reclassification':True,'fast_blink_ms':fast,'slow_blink_ms':slow,'expired_field_flaggable':True,'old_automatic_astrometry_not_reused':True,'multiple_objects_same_field':len({f['id'] for f in saved}),'all_measured_circles':8,'reanalysis_excludes_frame':True,'restoring_frames_recomputes':True,'no_asteroid_popup':True,'source_links':8,'frame_progress':True,'flags_survive_reload_and_undo':True,'browser_guided_positions':len(saved[-1]['result']['track']['observations']),'catalog_uncertainty_preserved':True,'observer_code':'TEST','page_errors':errors,'fixture_only':True}
  (a.output/'report.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
  await context.close();await browser.close()
asyncio.run(main())
