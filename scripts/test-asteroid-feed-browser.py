#!/usr/bin/env python3
"""Verify empty-to-search-to-review transitions with explicit isolated UI fixtures.

Uses real cached DECam frames. Candidate statuses are UI controls only; this
script does not claim a discovery and does not write to a production account.
"""
import argparse,asyncio,json,copy
from pathlib import Path
from urllib.parse import urlparse
from playwright.async_api import async_playwright
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--base-url',default='http://127.0.0.1:3112')
parser.add_argument('--worker-url',default='http://127.0.0.1:8112')
parser.add_argument('--output',type=Path,default=Path('output/playwright/asteroid-feed'))
a=parser.parse_args()
assert urlparse(a.worker_url).hostname in {'localhost','127.0.0.1'}
assert urlparse(a.base_url).hostname in {'localhost','127.0.0.1','exoplanet.world'}
a.output.mkdir(parents=True,exist_ok=True)
OWNER='e212b671-8112-4112-8112-000000000001';HEADERS={'Authorization':'Bearer asteroid-fixture-only'}
async def main():
 async with async_playwright() as p:
  browser=await p.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True)
  context=await browser.new_context(viewport={'width':1440,'height':1000});context.set_default_timeout(60000)
  response=await context.request.get(a.worker_url+'/asteroids/'+OWNER+'/jobs',headers=HEADERS)
  original=next(j for j in (await response.json())['items'] if j['dataset']=='DEC16A_20160503_8b7587f-VR-120357S')
  response=await context.request.get(a.worker_url+'/asteroids/'+OWNER+'/jobs/'+original['id'],headers=HEADERS)
  original=await response.json();tracks=[t for t in original['result']['tracks'] if t['images']['state']=='ready'][:2]
  state={'started':0,'stage':'new','continued':0};errors=[]
  job={**original,'mode':'images','survey':{'cursor':0,'searched':0,'failed':0,'known':0,'unchecked':0,'duplicates':0,'total':12,'batch':0}}
  for t in tracks:
   t['catalog_status']='unmatched';t['review']=None
   for o in t['observations']:o['uncertainty_arcsec']=.3
  async def routes(route):
   request=route.request;path=urlparse(request.url).path
   if path.startswith('/api/browser/runtime/'):return await route.continue_()
   if path=='/api/auth/session':return await route.fulfill(json={'user':{'id':OWNER,'email':'fixture@example.invalid','observerCode':'TEST','aavsoProfile':None}})
   if path=='/api/discovery/access':return await route.fulfill(json={'signed_in':True,'unlocked':True})
   if path=='/api/jobs':return await route.fulfill(json={'jobs':[]})
   if path=='/api/asteroids/jobs':
    if request.method=='POST':
     assert request.post_data_json=={'survey':True,'execution':'browser'};state['started']+=1;state['stage']='scanning'
     return await route.fulfill(json={**job,'state':'queued','result':None,'message':'Finding repeated public exposures'})
    return await route.fulfill(json={'items':[] if state['started']==0 else [job]})
   if path=='/api/asteroids/jobs/'+job['id']:
    if request.method=='POST':
     assert request.post_data_json=={'action':'continue'};state['continued']+=1;state['stage']='scanning'
     return await route.fulfill(json={**job,'state':'queued','message':'Searching more archive fields','result':{**job['result'],'tracks':[]}})
    ready=state['stage'] in {'empty','candidates'}
    active=tracks if state['stage']=='candidates' else []
    return await route.fulfill(json={**job,'survey':{**job['survey'],'cursor':1 if ready else 0,'searched':1 if ready else 0},'state':'ready' if ready else 'running','message':'Searching field 1 / 12',
      'result':{**job['result'],'tracks':active,'coordinate_frame':'ICRS','time_scale':'UTC','observatory':{'mpc_code':'W84'}}})
   if path.startswith('/api/asteroids/') and '/frames/' in path:
    response=await context.request.get(a.worker_url+'/asteroids/'+OWNER+'/'+path.removeprefix('/api/asteroids/'),headers=HEADERS)
    return await route.fulfill(response=response)
   if path.startswith('/api/'):return await route.fulfill(json={})
   await route.continue_()
  await context.route('**/api/**',routes)
  page=await context.new_page();page.on('pageerror',lambda e:errors.append(str(e)))
  await page.goto(a.base_url+'/asteroids',wait_until='domcontentloaded')
  await page.get_by_text('Searching field 1 / 12',exact=True).wait_for()
  assert state['started']==1
  assert await page.get_by_text('0 / 0',exact=True).count()==0
  assert await page.get_by_role('region',name='Asteroid review').count()==0
  state['stage']='empty'
  await page.get_by_text('No unmatched candidates in the searched fields.',exact=True).wait_for()
  await page.get_by_role('button',name='Search more fields',exact=True).click()
  await page.get_by_text('Searching field 1 / 12',exact=True).wait_for()
  assert state['continued']==1
  state['stage']='candidates'
  await page.get_by_role('button',name='Yes',exact=True).wait_for()
  await page.get_by_role('button',name='Pause frames',exact=True).wait_for()
  assert await page.get_by_role('region',name='Asteroid review').get_by_text('1 / 2',exact=True).is_visible()
  await page.screenshot(path=str(a.output/'ready.png'),full_page=True)
  await page.set_viewport_size({'width':390,'height':844});assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
  await page.screenshot(path=str(a.output/'mobile.png'),full_page=True)
  assert not errors,errors
  report={'automatic_search_once':True,'empty_state_has_action':True,'no_zero_navigation':True,'candidate_arrival_starts_review_and_autoplay':True,'mobile_no_overflow':True,'page_errors':errors,'fixture_only':True}
  (a.output/'report.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
  await context.close();await browser.close()
asyncio.run(main())
