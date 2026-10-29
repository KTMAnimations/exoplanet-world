"""Real completed TESS data, new method plots, exports and mobile interaction.

Uses a local Next server and explicitly mocked local authentication. No live
access control is bypassed and no contributor or production write is started.
"""
import asyncio
import json
import os
from pathlib import Path
from playwright.async_api import async_playwright

ROOT=Path(__file__).resolve().parents[1]
BASE=os.environ.get('MOONS_UI_URL','http://localhost:3187')


async def main():
    if not BASE.startswith(('http://localhost:','http://127.0.0.1:')):raise ValueError('Local test only.')
    detail=json.loads((ROOT/os.environ.get('MOONS_TEST_REPORT','runtime/moons-validation/methods-tess/report.json')).read_text())['detail']
    target=detail['target']['id'];errors=[];requests=[]
    expected_transits=sum(len(row['result']['measurement']['events']) for row in detail['results'] if row['stage']=='measure')
    kepler=any(product.get('mission')=='Kepler' for product in detail['target']['coverage']['products'])
    output=ROOT/('output/moons-methods-kepler' if kepler else 'output/moons-methods');output.mkdir(parents=True,exist_ok=True)
    async with async_playwright() as p:
        browser=await p.chromium.launch(channel='chrome',headless=True)
        page=await browser.new_page(viewport={'width':1440,'height':1100})
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.on('request',lambda request:requests.append(request.url))
        for path,value in [('auth/session',{'user':{'id':'local-test','name':'Local test'}}),('discovery/access',{'unlocked':True,'signed_in':True}),
                ('jobs',{'jobs':[]}),('moons/summary',{'targets':1,'completed_contributions':8,'contributors_online':0,'storage':{'stored_bytes':0,'reserved_bytes':0,'limit_bytes':1024}}),
                ('moons/contribute/status',{'peer':{'submitted':0,'active':False},'assignments':[],'recent':[]}),('moons/targets/'+target,detail)]:
            await page.route('**/api/'+path,lambda route,request,*,value=value:route.fulfill(json=value))
        await page.goto(BASE+'/moons/'+target)
        await page.locator('#coverage [data-plot-ready=true]').wait_for(timeout=60000)
        await page.locator('#light-curves [data-plot-ready=true]').wait_for(timeout=60000)
        await page.locator('#transits [data-plot-ready=true]').wait_for()
        assert await page.get_by_label('Transit',exact=True).locator('option').count()==expected_transits
        await page.get_by_text('Unmeasured or flagged transits',exact=False).click()
        if not kepler:assert await page.locator('#coverage').get_by_text('Observation gap',exact=True).count()>=3
        else:assert 'Kepler Q' in await page.get_by_label('Transit',exact=True).inner_text()
        methods=['Timing','Duration','Depth','Sampling aliases','Extra dips','Transit Origami','Residual stack']
        report={}
        for method in methods:
            await page.get_by_label('Search method',exact=True).select_option(method)
            await page.locator('#methods [data-plot-ready=true]').first.wait_for()
            await page.locator('#methods').scroll_into_view_if_needed()
            # Wait on the actual figure title after an asynchronous Bokeh redraw.
            await page.wait_for_timeout(250)
            charts=page.locator('#methods [data-plot-ready=true]')
            assert await charts.count()>=1
            async with page.expect_download() as downloaded:
                await charts.first.get_by_role('button',name='CSV',exact=True).click()
            artifact=output/(method.lower().replace(' ','-')+'.csv');await (await downloaded.value).save_as(artifact)
            assert artifact.stat().st_size>100 and 'NaN' not in artifact.read_text()
            await page.screenshot(path=str(output/(method.lower().replace(' ','-')+'.png')))
            report[method]={'plots':await charts.count(),'csv_bytes':artifact.stat().st_size}
        await page.get_by_label('Search method',exact=True).select_option('Transit Origami')
        await page.locator('#methods [data-plot-ready=true]').first.wait_for()
        await page.set_viewport_size({'width':390,'height':844})
        await page.locator('#methods').scroll_into_view_if_needed();await page.wait_for_timeout(300)
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        await page.screenshot(path=str(output/'mobile-origami.png'))
        assert not errors,errors
        assert not any('/contribute/poll' in request for request in requests)
        report.update(browser_errors=errors,mobile_overflow=False,real_transits=expected_transits)
        (output/'validation.json').write_text(json.dumps(report,indent=2));print(json.dumps(report),flush=True)
        await browser.close()


if __name__=='__main__':asyncio.run(main())
