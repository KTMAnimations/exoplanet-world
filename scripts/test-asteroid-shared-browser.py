#!/usr/bin/env python3
"""Two isolated accounts reuse real image thumbnails through the production API.

Prepare with scripts/prepare-asteroid-shared-fixture.py, then run the loopback
scripts/fixtures/asteroids-api.py with its reported root. These candidate labels
are explicit UI controls, not discovery evidence. All account/API writes are
intercepted to the loopback fixture even when --base-url is production.
"""
import argparse,asyncio,json
from pathlib import Path
from urllib.parse import urlparse
from playwright.async_api import async_playwright
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--base-url',default='http://127.0.0.1:3112')
p.add_argument('--output',type=Path,default=Path('output/playwright/asteroids-shared'))
a=p.parse_args();assert urlparse(a.base_url).hostname in {'127.0.0.1','localhost','exoplanet.world'}
a.output.mkdir(parents=True,exist_ok=True)
f=json.loads(Path('runtime/asteroids-shared-ui-fixture.json').read_text());worker='http://127.0.0.1:8112/asteroids/'
headers={'Authorization':'Bearer asteroid-fixture-only','Content-Type':'application/json'}
async def main():
 async with async_playwright() as p:
  browser=await p.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True)
  errors=[];computations=[];downloads=[];reviews=[];contexts=[]
  for account in f['accounts']:
   context=await browser.new_context(viewport={'width':1440,'height':1000});contexts.append(context)
   context.set_default_timeout(60000)
   async def routes(route,request,*,account=account,context=context):
    request=route.request;path=urlparse(request.url).path
    if path=='/api/auth/session':return await route.fulfill(json={'user':{'id':account['owner'],'email':'fixture@example.invalid','observerCode':account['code'],'aavsoProfile':None}})
    if path=='/api/discovery/access':return await route.fulfill(json={'signed_in':True,'unlocked':True})
    if path=='/api/jobs':return await route.fulfill(json={'jobs':[]})
    if path.startswith('/api/asteroids/'):
     if '/device/' in path:downloads.append(path)
     body=request.post_data_json if request.method=='POST' else None
     if path.endswith('/review'):
      # Same authenticated identity injection as the Next.js proxy.
      body={**body,'observer_code':account['code'],'reviewer_id':account['owner']};reviews.append(body)
     response=await context.request.fetch(worker+account['owner']+'/'+path.removeprefix('/api/asteroids/'),method=request.method,headers=headers,data=body)
     return await route.fulfill(response=response)
    if path.startswith('/api/'):return await route.fulfill(json={})
    if path.startswith('/browser/'):computations.append(path)
    await route.continue_()
   await context.route('**/*',routes)
  # Restore only these explicitly disposable fixture decisions for repeat runs.
  for account,context in zip(f['accounts'],contexts):
   assert (await context.request.post(worker+account['owner']+'/measurer',headers=headers,data={'name':'T. Est','consent':True,'observer_code':account['code']})).ok
   response=await context.request.get(worker+account['owner']+'/jobs/'+account['job'],headers=headers)
   for t in ((await response.json()).get('result') or {}).get('tracks',[]):
    if t.get('review') and t['review']['decision']!='unreviewed':
     response=await context.request.post(worker+account['owner']+'/jobs/'+account['job']+'/tracks/'+t['id']+'/review',headers=headers,data={'decision':'unreviewed','observer_code':account['code'],'reviewer_id':account['owner']})
     assert response.ok
  first=await contexts[0].new_page();first.on('pageerror',lambda e:errors.append(str(e)))
  await first.goto(a.base_url+'/asteroids',wait_until='domcontentloaded')
  await first.get_by_role('button',name='Pause frames',exact=True).wait_for()
  await first.get_by_role('button',name='Artifact',exact=True).click()
  await first.get_by_text('Review complete.',exact=True).wait_for()
  second=await contexts[1].new_page();second.on('pageerror',lambda e:errors.append(str(e)))
  await second.goto(a.base_url+'/asteroids',wait_until='domcontentloaded')
  await second.wait_for_function("[...document.querySelectorAll('button')].some(b=>['Load images','Artifact'].includes(b.textContent.trim()))")
  load=second.get_by_role('button',name='Load images',exact=True)
  if await load.count():await load.click()
  await second.get_by_text('Independent review · unconfirmed',exact=True).wait_for()
  await second.get_by_role('button',name='Pause frames',exact=True).wait_for()
  assert await second.get_by_text('FIRST',exact=True).count()==0
  await second.screenshot(path=str(a.output/'independent-review.png'),full_page=True)
  await second.set_viewport_size({'width':390,'height':844});assert await second.evaluate('document.documentElement.scrollWidth<=innerWidth')
  await second.screenshot(path=str(a.output/'mobile.png'),full_page=True)
  await second.get_by_role('button',name='Artifact',exact=True).click()
  await second.get_by_text('Review complete.',exact=True).wait_for()
  response=await contexts[0].request.get(worker+f['accounts'][0]['owner']+'/jobs/'+f['accounts'][0]['job']+'/export',headers=headers)
  evidence=await response.json();shared=evidence['result']['tracks'][0]['shared_review']
  assert shared['state']=='agreement'
  assert {r['observer_code'] for r in shared['reviews']}=={'FIRST','SECOND'}
  assert len(reviews)==2 and not computations and not downloads and not errors,(computations,downloads,errors)
  report={'two_account_review':True,'saved_real_images_autoplay':True,'independent_review_label':True,'prior_vote_hidden':True,
   'no_fits_or_science_downloads':True,'both_observer_codes_retained':True,'agreement_exported':True,'mobile_no_overflow':True,'page_errors':errors,'fixture_only':True}
  (a.output/'report.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
  for context in contexts:await context.close()
  await browser.close()
asyncio.run(main())
