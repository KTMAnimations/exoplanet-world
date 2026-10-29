#!/usr/bin/env python3
"""Replay real cached FITS bytes through native and actual device pixel analysis."""
import argparse,asyncio,json,sys,shutil
from pathlib import Path
from urllib.parse import urlparse
from playwright.async_api import async_playwright
import numpy as np
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'services/worker'))
from app.asteroids import browser_pixels,pixels
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--base-url',default='http://127.0.0.1:3112')
parser.add_argument('--fixture',type=Path,default=ROOT/'runtime/asteroids-device-fixture.json')
parser.add_argument('--output',type=Path,default=ROOT/'output/playwright/asteroid-pixels')
a=parser.parse_args();a.output.mkdir(parents=True,exist_ok=True)
f=json.loads(a.fixture.read_text());work=f['packet'];native_root=ROOT/'runtime/asteroids-device-native';native_root.mkdir(exist_ok=True)
for i,item in enumerate(work['files']):shutil.copyfile(ROOT/f['path']/item['stored_path'],native_root/f'input-{i}.fits.gz')
browser_pixels.analyze(json.dumps(work),native_root)
native=json.loads(browser_pixels.finalize(json.dumps(f['checks'])))
# Independent native entry point, with the ordinary archive/cache adapters.
reference=pixels.run(work['search'],ROOT/'runtime/asteroids-feed-opposition-pilot/field-001')
assert native['result']['detections']==reference['detections']
assert [t['catalog_status'] for t in native['result']['tracks']]==[t['catalog_status'] for t in reference['tracks']]
async def main():
 async with async_playwright() as p:
  browser=await p.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True)
  context=await browser.new_context();requests=[];context.on('request',lambda r:requests.append({'method':r.method,'url':r.url}))
  async def routes(route):
   path=urlparse(route.request.url).path
   if '/device/' in path and '/files/' in path:
    index=int(path.rsplit('/',1)[1]);return await route.fulfill(path=str(ROOT/f['path']/work['files'][index]['stored_path']),content_type='application/gzip')
   if '/device/' in path and '/known/' in path:
    return await route.fulfill(json=f['checks'][int(path.rsplit('/',1)[1])])
   await route.continue_()
  await context.route('**/api/asteroids/**',routes)
  page=await context.new_page();url=a.base_url+'/local-pixel-test'
  await page.route(url,lambda r:r.fulfill(content_type='text/html',body='<title>Device pixel parity</title>'))
  await page.goto(url)
  result=await page.evaluate('''async input=>{
   const {worker:url}=await(await fetch('/browser/asteroids-pixels-bootstrap.json',{cache:'no-store'})).json();
   const worker=new Worker(url),progress=[];
   try{return await new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>reject(Error('Pixel worker timeout')),600000);
    worker.onerror=e=>{clearTimeout(timer);reject(Error(e.message));};
    worker.onmessage=({data})=>{
     if(data.event==='progress')progress.push(data.message);
     if(data.event==='error'){clearTimeout(timer);reject(Error(data.message));}
     if(data.event==='result'){clearTimeout(timer);resolve({submission:data.submission,progress});}
    };worker.postMessage(input);
   });}finally{worker.terminate();}
  }''',{'id':work['id'],'jobId':f['job'],'packet':work})
  (a.output/'browser-result.json').write_text(json.dumps(result))
  actual=result['submission']['result'];expected=native['result']
  assert actual['implementation_sha256']==expected['implementation_sha256']
  assert actual['detections']==expected['detections'],(actual['detections'],expected['detections'])
  assert len(actual['tracks'])==len(expected['tracks'])
  errors=[]
  for first,second in zip(actual['tracks'],expected['tracks']):
   assert first['catalog_status']==second['catalog_status']
   assert [o['exposure'] for o in first['observations']]==[o['exposure'] for o in second['observations']]
   for x,y in zip(first['observations'],second['observations']):
    errors.append(np.hypot((x['ra']-y['ra'])*np.cos(np.deg2rad(y['dec'])),x['dec']-y['dec'])*3600)
  assert max(errors,default=0)<.001,errors
  assert all(r['method']=='GET' and urlparse(r['url']).netloc==urlparse(a.base_url).netloc for r in requests)
  report={'real_source_frames':len(work['rows']),'native_browser_agreement':True,'detections':actual['detections'],'tracks':len(actual['tracks']),
          'maximum_coordinate_difference_arcsec':max(errors,default=0),'same_origin_get_only':True,'source_hashes':actual['implementation_sha256']}
  (a.output/'report.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
  await context.close();await browser.close()
asyncio.run(main())
