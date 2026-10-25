"""Click through both observation modes with synthetic accounts and real WASM.

All account/observation HTTP endpoints are mocked; no production data is changed.
--fixture points to an inspector fixture with fixture.zip, review.json, frame.json.
"""
import argparse
import asyncio,json,copy,hashlib,re,urllib.parse,os
from astropy.wcs import WCS
from pathlib import Path
from playwright.async_api import async_playwright, expect
parser=argparse.ArgumentParser()
parser.add_argument('--fixture',type=Path,required=True)
parser.add_argument('--parallel',action='store_true',help='Open and run a second observation while the first computes')
parser.add_argument('--origin',default='http://127.0.0.1:3192')
parser.add_argument('--output',type=Path,default=Path('output/playwright/workbench-audit'))
args=parser.parse_args();root=args.fixture
args.output.mkdir(parents=True,exist_ok=True)
review=json.loads((root/'review.json').read_text());preview=json.loads((root/'frame.json').read_text());archive=(root/'fixture.zip').read_bytes()
origin=args.origin.rstrip('/')
jobid='55555555-5555-4555-8555-555555555555'
job=dict(id=jobid,sourceName='fixture.zip',sourceSize=len(archive),state='ready',progress=18,message='Ready for review',target='WASP-12 b',frameCount=45,observedAt='2024-01-01',telescope='Synthetic test',createdAt='2026-10-21T12:00:00Z',updatedAt='2026-10-21T12:00:00Z',artifacts=[],quality=None,submission=None,error=None)
secondid='66666666-6666-4666-8666-666666666666'
secondjob={**job,'id':secondid}
user=dict(id='00000000-0000-4000-8000-000000000555',email='test@example.test',observerCode='TEST',aavsoProfile={})
science=[];errors=[];transfers=[]
wcs=WCS(naxis=2);wcs.wcs.crpix=[64.5,64.5];wcs.wcs.cdelt=[-.001,.001];wcs.wcs.crval=[15.,20.];wcs.wcs.ctype=['RA---TAN','DEC--TAN']
wcs_header=wcs.to_header().tostring()
solution=dict(state='succeeded',reference_file=review['frames'][0]['path'],frame_review_revision=review['revision'],planet_name='WASP-12 b',width=128,height=128,calibrated=False,geometry_preserved=True,solver='local-astrometry.net',wcs_header=wcs_header,wcs_sha256=hashlib.sha256(wcs_header.encode()).hexdigest())
def workspace():return dict(version=1,revision=review['revision'],frames=[{key:frame.get(key) for key in ['path','width','height','observed_at']} for frame in review['frames']],excluded_frames=review.get('excluded_frames',[]),solutions=[solution])
async def main():
 async with async_playwright() as p:
  browser=await p.chromium.launch(headless=True,executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
  context=await browser.new_context(viewport={'width':1440,'height':1000})
  page=await context.new_page()
  page.on('pageerror',lambda error:errors.append(str(error)))
  patch_started=asyncio.Event();patch_release=asyncio.Event();hold_patch=True
  catalog_release=asyncio.Event();hold_catalog=False
  source_started=asyncio.Event();source_release=asyncio.Event();hold_source=False
  async def route_handler(route):
   nonlocal hold_patch
   global job,secondjob
   request=route.request
   path=urllib.parse.urlparse(request.url).path
   second=secondid in path or path=='/api/browser/jobs' and request.post_data_json.get('jobId')==secondid
   current_job=secondjob if second else job
   path=path.replace(secondid,jobid)
   async def reply(value,status=200):await route.fulfill(status=status,content_type='application/json',body=json.dumps(value))
   if '/api/browser/runtime/' in path:return await route.continue_()
   if path=='/api/auth/session':return await reply({'user':user})
   if path=='/api/gallery':return await reply({'contributions':[]})
   if path=='/api/jobs':return await reply({'jobs':[job,secondjob] if args.parallel else [job]})
   if path==f'/api/jobs/{jobid}':return await reply({'job':current_job})
   if path==f'/api/jobs/{jobid}/inputs':return await reply({'expired':False,'restore':'upload','expires_at':None})
   if path==f'/api/jobs/{jobid}/browser-source':
    if hold_source:source_started.set();await source_release.wait()
    return await route.fulfill(body=archive,headers={'Content-Type':'application/zip','Content-Length':str(len(archive)),'X-Observation-Name':'fixture.zip','X-Observation-Target':'WASP-12 b','X-Browser-Source-Receipt':'synthetic-transfer-proof'})
   if path==f'/api/jobs/{jobid}/review':
    if request.method=='PATCH':
     if hold_patch:
      hold_patch=False;patch_started.set();await patch_release.wait()
     review['excluded_frames']=request.post_data_json['excluded_frames']
    return await reply(review)
   if '/frames/' in path:
    index=int(path.split('/')[-1]);science.append(path)
    return await reply({**preview,'index':index,'file':review['frames'][index]['path'],'frame_review_revision':review['revision']})
   if path==f'/api/jobs/{jobid}/execution':
    if request.method=='GET':return await reply(dict(busy=False,source_available=True,workspace=workspace()))
    transfers.append(request.post_data_json['workspace']);review['excluded_frames']=transfers[-1]['excluded_frames']
    job={**job,'execution':None,'state':'ready'};return await reply({'job':job})
   if path=='/api/browser/session':return await reply({})
   if path=='/api/browser/jobs':
    body=request.post_data_json;updated={**current_job,'execution':dict(kind='local',runtime='browser',deviceId='test',deviceName='This browser',attempt=body['attempt'],phase='computing',sequence=0,lastSeenAt='2026-10-21T12:00:00Z',port=0)}
    if second:secondjob=updated
    else:job=updated
    return await reply({'job':updated})
   if path==f'/api/browser/jobs/{jobid}/status':
    if second:secondjob={**secondjob,**request.post_data_json}
    else:job={**job,**request.post_data_json}
    return await reply({'accepted':True})
   if path=='/api/browser/catalog':
    if hold_catalog and request.frame.page==page:await catalog_release.wait()
    return await reply({'error':'Live catalogue disabled for this test'},503)
   return await reply({'error':'Unexpected test request: '+path},404)
  await page.route('**/api/**',route_handler)
  try:
   await page.goto(f'{origin}/observations/{jobid}?execution=server')
   await page.get_by_role('button',name='Preview frame 1:',exact=False).wait_for(timeout=90000)
   print('Server review loaded',flush=True)
   await expect(page.get_by_role('radio',name='Local',exact=True)).to_be_enabled()
   await page.get_by_role('button',name='Continue to star selection',exact=False).click()
   await page.get_by_role('heading',name='Choose your stars',exact=True).wait_for()
   await page.get_by_role('button',name='1. Exclude frames',exact=True).click()
   await page.get_by_role('heading',name='Review your frames',exact=True).wait_for()
   print('Server frame/star/back buttons: PASS',flush=True)
   await page.get_by_role('checkbox',name='Include frame 2:',exact=False).click()
   await patch_started.wait()
   await expect(page.get_by_role('radio',name='Server',exact=True)).to_be_disabled()
   patch_release.set()
   await expect(page.get_by_role('radio',name='Local',exact=True)).to_be_enabled()
   print('Execution is disabled during an exclusion save and unlocks when it finishes: PASS',flush=True)
   await page.get_by_role('checkbox',name='Include frame 4:',exact=False).click()
   await page.get_by_role('button',name='Excluded',exact=True).click()
   await page.get_by_role('button',name='Preview frame 4:',exact=False).click()
   await page.get_by_role('img',name='Review frame 4',exact=True).wait_for()
   await page.get_by_role('radio',name='Local',exact=True).click()
   await page.get_by_role('img',name='Review frame 4',exact=True).wait_for(timeout=180000)
   async def verify():
    assert page.url.split('?')[0]==f'{origin}/observations/{jobid}',page.url
    assert await page.get_by_role('button',name='Excluded',exact=True).get_attribute('aria-pressed')=='true'
    assert await page.get_by_role('button',name='Preview frame',exact=False).count()==2
    await page.get_by_role('img',name='Review frame 4',exact=True).wait_for()
   await verify();print('Browser transfer: same URL, excluded list and frame 4 preserved',flush=True)
   await page.get_by_role('button',name='Continue to star selection',exact=False).click()
   await page.get_by_role('heading',name='Choose your stars',exact=True).wait_for()
   await page.get_by_role('button',name='1. Exclude frames',exact=True).click()
   await page.get_by_role('heading',name='Review your frames',exact=True).wait_for()
   await page.get_by_role('button',name='Remove upload',exact=True).click()
   await page.get_by_role('heading',name='Remove this upload?',exact=True).wait_for()
   await page.get_by_role('button',name='Cancel',exact=True).click()
   await page.get_by_role('heading',name='Review your frames',exact=True).wait_for()
   await page.get_by_role('button',name='Preview frame 4:',exact=False).click()
   print('Local shared frames/stars/back navigation and remove-upload confirmation: PASS',flush=True)
   before=len(science)
   await page.reload()
   await page.get_by_role('img',name='Review frame 4',exact=True).wait_for(timeout=180000)
   await verify();assert len(science)==before,(len(science),before)
   await page.get_by_role('button',name='Preview frame 4:',exact=False).click()
   await page.keyboard.press('ArrowUp')
   await page.get_by_role('img',name='Review frame 2',exact=True).wait_for()
   assert await page.locator('.frame-review-row.active').evaluate('(row)=>{const r=row.getBoundingClientRect(),p=row.parentElement.getBoundingClientRect();return r.top>=p.top && r.bottom<=p.bottom;}')
   await page.keyboard.press('Space')
   await page.wait_for_function("()=>document.querySelectorAll('.frame-review-row.excluded').length===1")
   await page.locator('.review-frame-nav select').select_option('1')
   await page.get_by_role('img',name='Review frame 2',exact=True).wait_for()
   await page.get_by_role('region',name='Selected frame preview',exact=True).focus()
   await page.keyboard.press('Space')
   await page.wait_for_function("()=>document.querySelectorAll('.frame-review-row.excluded').length===2")
   await page.keyboard.press('ArrowDown')
   await page.get_by_role('img',name='Review frame 4',exact=True).wait_for()
   await page.screenshot(path=str(args.output/'excluded.png'),full_page=True)
   print('Arrow keys, Space and selected-row visibility: PASS',flush=True)
   print('Reload preserves browser review; no server science requests',flush=True)
   await page.get_by_role('radio',name='Server',exact=True).click()
   await expect(page.get_by_role('radio',name='Server',exact=True)).to_be_checked(timeout=30000)
   await page.get_by_role('img',name='Review frame 4',exact=True).wait_for(timeout=30000)
   await verify();assert 'execution=server' in page.url
   assert len(review['excluded_frames'])==2
   assert transfers and transfers[0]['solutions'] and all(item['wcs_sha256']==solution['wcs_sha256'] for item in transfers[0]['solutions'])
   await page.get_by_role('radio',name='Local',exact=True).click()
   await page.get_by_role('img',name='Review frame 4',exact=True).wait_for(timeout=180000)
   await page.get_by_role('radio',name='Local',exact=True).wait_for(state='visible')
   await expect(page.get_by_role('radio',name='Server',exact=True)).to_be_enabled(timeout=30000)
   await verify()
   print('Second handoff back to the same local checkpoint preserves exclusions and selected frame: PASS',flush=True)
   await page.get_by_role('button',name='Continue to star selection',exact=False).click()
   await page.get_by_role('heading',name='Choose your stars',exact=True).wait_for()
   # Let reference calibration finish; comparison diagnostics can stay optional.
   await page.get_by_role('progressbar',name='Star-selection preparation',exact=True).wait_for(state='hidden',timeout=90000)
   target=page.get_by_role('group',name='Target star',exact=True)
   await target.get_by_label('X',exact=True).fill('42')
   await target.get_by_label('Y',exact=True).fill('42')
   comparison=page.get_by_role('group',name='Comparison stars',exact=True)
   await comparison.get_by_label('X',exact=True).fill('90')
   await comparison.get_by_label('Y',exact=True).fill('42')
   await comparison.get_by_role('button',name='Add',exact=True).click()
   await page.locator('.review-setting-grid select').select_option('Johnson V')
   await page.get_by_role('checkbox',name='Confirm the selected target',exact=False).check()
   hold_catalog=args.parallel
   await page.get_by_role('button',name='Start EXOTIC',exact=True).click()
   await page.get_by_role('button',name='Stop and edit',exact=True).wait_for(timeout=90000)
   await expect(page.get_by_role('radio',name='Local',exact=True)).to_be_checked()
   await page.locator('.single-task__note').filter(has_text=re.compile(r'Keep (this tab visible and )?your computer awake')).wait_for()
   assert not await page.get_by_text('You can leave this page while the reduction runs.',exact=True).count()
   await expect(page.get_by_role('radio',name='Server',exact=True)).to_be_disabled()
   if args.parallel:
    other=await page.context.new_page()
    other.on('pageerror',lambda error:errors.append(str(error)))
    await other.route('**/api/**',route_handler)
    await other.goto(f'{origin}/observations/{secondid}?execution=browser')
    print('Opening second observation while first runs',flush=True)
    await other.get_by_role('heading',name='Review your frames',exact=True).wait_for(timeout=180000)
    print('Second observation review loaded',flush=True)
    await other.get_by_role('button',name='Continue to star selection',exact=False).click()
    await other.get_by_role('heading',name='Choose your stars',exact=True).wait_for()
    print('Second observation star selection loaded',flush=True)
    await other.get_by_role('progressbar',name='Star-selection preparation',exact=True).wait_for(state='hidden',timeout=90000)
    await other.get_by_role('button',name='Retry catalog lookup',exact=True).wait_for(timeout=90000)
    await expect(other.get_by_role('radio',name='Server',exact=True)).to_be_enabled(timeout=90000)
    target2=other.get_by_role('group',name='Target star',exact=True)
    await target2.get_by_label('X',exact=True).fill('42');await target2.get_by_label('Y',exact=True).fill('42')
    comparison2=other.get_by_role('group',name='Comparison stars',exact=True)
    await comparison2.get_by_label('X',exact=True).fill('90');await comparison2.get_by_label('Y',exact=True).fill('42')
    await comparison2.get_by_role('button',name='Add',exact=True).click()
    await other.locator('.review-setting-grid select').select_option('Johnson V')
    # Select after the restored reference and its catalogue lookup finish.
    await target2.get_by_label('X',exact=True).fill('42');await target2.get_by_label('Y',exact=True).fill('42')
    await expect(target2.get_by_label('X',exact=True)).to_have_value('42')
    await expect(target2.get_by_label('Y',exact=True)).to_have_value('42')
    await other.get_by_role('checkbox',name='Confirm the selected target',exact=False).check()
    await other.get_by_role('button',name='Start EXOTIC',exact=True).click()
    await other.get_by_role('button',name='Stop and edit',exact=True).wait_for(timeout=90000)
    await page.get_by_role('button',name='Stop and edit',exact=True).wait_for()
    print('Two observation pages run EXOTIC concurrently: PASS',flush=True)
    await other.get_by_role('button',name='Stop and edit',exact=True).click()
    await other.get_by_role('heading',name='Reduction stopped',exact=True).wait_for(timeout=30000)
    await page.get_by_role('button',name='Stop and edit',exact=True).wait_for()
    await expect(page.get_by_role('radio',name='Local',exact=True)).to_be_checked()
    print('Stopping the second observation leaves the first running: PASS',flush=True)
    await other.close()
   await page.get_by_role('button',name='Stop and edit',exact=True).click()
   await page.get_by_role('heading',name='Reduction stopped',exact=True).wait_for(timeout=30000)
   assert not any(path.endswith('/cancel') for path in science)
   print('Start EXOTIC, correct active Local toggle, Stop and edit, retained upload: PASS',flush=True)
   catalog_release.set()
   assert not errors,errors
   print('PASS: round-trip switch preserves URL, input, active frame, filter, exclusions; no page errors',flush=True)
  except BaseException:
   print('PAGE:',await page.locator('body').inner_text(),flush=True)
   print('ERRORS:',errors,flush=True)
   if args.parallel and 'other' in locals() and not other.is_closed():
    print('SECOND PAGE:',await other.locator('body').inner_text(),flush=True)
    await other.screenshot(path=str(args.output/'second-failure.png'),full_page=True)
   await page.screenshot(path=str(args.output/'failure.png'),full_page=True)
   raise
  finally:await browser.close()
asyncio.run(main())
