#!/usr/bin/env python3
"""User-requested real-image browser analysis through isolated worker persistence."""
import argparse,asyncio,json
from pathlib import Path
from urllib.parse import urlparse
from playwright.async_api import async_playwright
parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--base-url',default='http://127.0.0.1:3112');parser.add_argument('--output',type=Path,default=Path('output/playwright/asteroid-device-ui'));a=parser.parse_args();a.output.mkdir(parents=True,exist_ok=True)
f=json.loads(Path('runtime/asteroids-device-fixture.json').read_text());owner=f['owner'];job=f['job'];worker='http://127.0.0.1:8112/asteroids/'+owner
headers={'Authorization':'Bearer asteroid-fixture-only','Content-Type':'application/json'}
async def main():
 async with async_playwright() as p:
  browser=await p.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True)
  context=await browser.new_context(viewport={'width':1440,'height':1000});context.set_default_timeout(120000)
  source_gets=[];saves=[];errors=[]
  async def routes(route):
   request=route.request;path=urlparse(request.url).path
   if path.startswith('/api/browser/runtime/'):return await route.continue_()
   if path=='/api/auth/session':return await route.fulfill(json={'user':{'id':owner,'email':'fixture@example.invalid','observerCode':'TEST','aavsoProfile':None}})
   if path=='/api/discovery/access':return await route.fulfill(json={'signed_in':True,'unlocked':True})
   if path=='/api/jobs':return await route.fulfill(json={'jobs':[]})
   if path=='/api/asteroids/jobs' and request.method=='GET':
    response=await context.request.get(worker+'/jobs/'+job,headers=headers);record=await response.json()
    # Treat this real cached field as the account's default for this UI test only.
    return await route.fulfill(json={'items':[{**record,'survey':{'cursor':0,'searched':0,'failed':0,'known':0,'unchecked':0,'total':1,'batch':0}}]})
   if path.startswith('/api/asteroids/'):
    if '/files/' in path:source_gets.append(path)
    if '/known/' in path:return await route.fulfill(json=f['checks'][int(path.rsplit('/',1)[1])])
    if path.endswith('/result'):
     saves.append(request.post_data_json);assert saves[-1]['result']['execution']=='browser'
    response=await context.request.fetch(worker+'/'+path.removeprefix('/api/asteroids/'),method=request.method,headers=headers,data=request.post_data,timeout=120000)
    return await route.fulfill(response=response)
   if path.startswith('/api/'):return await route.fulfill(json={})
   await route.continue_()
  await context.route('**/api/**',routes)
  page=await context.new_page();page.on('pageerror',lambda e:errors.append(str(e)))
  await page.goto(a.base_url+'/asteroids',wait_until='domcontentloaded')
  await page.get_by_role('button',name='Analyze field',exact=True).wait_for()
  assert not source_gets and not saves
  await page.get_by_role('button',name='Analyze field',exact=True).click()
  await page.get_by_text('No unmatched candidates in the searched fields.',exact=True).wait_for(timeout=600000)
  assert len(saves)==1 and len(source_gets)==len(f['packet']['files'])
  assert all(t['catalog_status']=='ambiguous' for t in saves[0]['result']['tracks'])
  response=await context.request.get(worker+'/jobs/'+job,headers=headers);saved=await response.json()
  assert saved['result']['execution']=='browser' and not saved['device_work']
  assert await page.get_by_role('button',name='Yes',exact=True).count()==0
  assert not errors,errors
  await page.screenshot(path=str(a.output/'complete.png'),full_page=True)
  report={'starts_only_on_request':True,'real_source_files':len(source_gets),'saved_device_results':len(saves),'catalog_uncertain_excluded':True,'no_server_detector_fixture':True,'page_errors':errors}
  (a.output/'report.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
  await context.close();await browser.close()
asyncio.run(main())
