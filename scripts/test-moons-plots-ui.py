"""Exercise real Bokeh charts in Chrome against explicitly synthetic UI data.

Run a local Next server at MOONS_UI_URL (default http://localhost:3111).
No contribution is started, and no scientific result is published.
"""
import asyncio
import copy
import hashlib
import json
import math
import os
from pathlib import Path
from playwright.async_api import async_playwright

ROOT=Path(__file__).resolve().parents[1]
BASE=os.environ.get('MOONS_UI_URL','http://localhost:3111')
TARGET='a'*64;RUN='b'*64

def fixture():
    curves=[]
    for cycle in (0,1):
        points=[]
        for i in range(121):
            hours=-6+i/10
            planet=1-.01*math.exp(-(hours/1.1)**8)
            moon=planet-.0005*math.exp(-((hours-2)/.4)**2)
            observed=moon+.0003*math.sin(i*1.7)
            points.append([100+cycle*10+hours/24,observed,planet,moon,.0002,4])
        curves.append({'cycle':cycle,'sector':1,'held_out':bool(cycle),'has_moon':True,'center_btjd':100+cycle*10,'points':points,'original_points':484})
    events=[{'cycle':i,'sector':1,'state':'measured','timing_residual_seconds':20*math.sin(i),'midpoint_error_seconds':3,
        'midpoint_btjd':100+i*10,'duration_hours':3,'duration_error_hours':.01,'depth_ppm':10000,'depth_error_ppm':200} for i in range(8)]
    return {'target':{'id':TARGET,'name':'UI TEST DATA','host':'UI TEST DATA','tic':'123','parameters':{'pl_orbper':10},
        'coverage':{'state':'available','products':[]},'assessment':{'state':'awaiting-independent-check'}},'tasks':[],
        'results':[{'id':RUN,'stage':'joint','result':{'science':'test','inputs':[],
            'fit':{'state':'search-budget-reached'},'review_curves':{'events':curves,'available_events':2,'scope':'Synthetic UI test data.','sampled_events':False},
            'indicators':{'events':events,'usable_event_count':8,'excluded_event_count':0}}}]}

async def main():
    output=ROOT/'output/moons-plots';output.mkdir(parents=True,exist_ok=True)
    data=fixture();errors=[];requests=[]
    original_curves=copy.deepcopy(data['results'][0]['result']['review_curves'])
    async with async_playwright() as p:
        browser=await p.chromium.launch(channel='chrome',headless=True)
        page=await browser.new_page(viewport={'width':1440,'height':1050})
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.on('request',lambda r:requests.append(r.url))
        await page.route('**/api/moons/targets/'+TARGET+'*',lambda route:route.fulfill(json=data))
        await page.route('**/api/moons/summary',lambda route:route.fulfill(json={'targets':1,'completed_contributions':1,'contributors_online':0,'storage':{'stored_bytes':0,'reserved_bytes':0,'limit_bytes':1024}}))
        await page.route('**/api/moons/contribute/status',lambda route:route.fulfill(json={'peer':{'submitted':0,'active':False},'assignments':[],'recent':[]}))
        await page.route('**/api/auth/session',lambda route:route.fulfill(json={'user':{'id':'local-ui-test','name':'UI test','email':'local@example.invalid'}}))
        await page.route('**/api/discovery/access',lambda route:route.fulfill(json={'unlocked':True,'signed_in':True}))
        await page.route('**/api/jobs',lambda route:route.fulfill(json={'jobs':[]}))
        await page.goto(BASE+'/moons/'+TARGET+'/runs/'+RUN+'#light-curves')
        chart=page.locator('#light-curves [data-plot-ready=true]');await chart.wait_for(timeout=60000)
        await page.locator('#transits [data-plot-ready=true]').wait_for()
        assert await page.evaluate('Bokeh.version')=='3.4.1'
        visibility="""() => Bokeh.documents.flatMap(d=>Array.from(d.all_models)).find(m=>m.type==='Figure' && m.title.text.startsWith('Observed −')).visible"""
        assert not await page.evaluate(visibility)
        await page.get_by_label('Flux residuals',exact=True).check()
        assert await page.evaluate(visibility)
        # Both panels share exactly one range. Inspect library state only to
        # check the result of real pointer and keyboard interactions below.
        read="""() => Bokeh.documents.flatMap(d=>Array.from(d.all_models)).filter(m=>m.type==='Figure' && !m.title.text.startsWith('Reference:')).map(m=>({title:m.title.text,id:m.x_range.id,start:m.x_range.start,end:m.x_range.end}))"""
        before=await page.evaluate(read);assert len(before)==2 and before[0]['id']==before[1]['id']
        await chart.get_by_role('button',name='Zoom',exact=True).click()
        canvas=chart.locator('canvas').first;box=await canvas.bounding_box()
        await page.mouse.move(box['x']+box['width']*.3,box['y']+90)
        await page.mouse.down();await page.mouse.move(box['x']+box['width']*.65,box['y']+250,steps=12);await page.mouse.up()
        await page.wait_for_timeout(250)
        zoomed=await page.evaluate(read)
        assert zoomed[0]['end']-zoomed[0]['start'] < before[0]['end']-before[0]['start'],zoomed
        assert zoomed[0]['start']==zoomed[1]['start'] and zoomed[0]['end']==zoomed[1]['end']
        # Status polling must not recreate the chart or discard the user's zoom.
        await page.wait_for_timeout(15500)
        assert await page.evaluate(read)==zoomed
        await chart.get_by_role('button',name='Reset',exact=True).click()
        reset=await page.evaluate(read);assert abs(reset[0]['start']-before[0]['start'])<1e-8
        # Toggling the moon changes the residual reference as well as the model.
        await page.get_by_label('Planet + fitted exomoon',exact=True).uncheck()
        assert any(x['title']=='Observed − planet model' for x in await page.evaluate(read))
        await page.get_by_label('Planet + fitted exomoon',exact=True).check()
        assert any(x['title']=='Observed − planet + exomoon model' for x in await page.evaluate(read))
        for label,suffix in [('CSV','.csv'),('PNG','.png')]:
            async with page.expect_download() as download:
                await chart.get_by_role('button',name=label,exact=True).click()
            result=await download.value;path=output/('light-curve'+suffix);await result.save_as(path)
            assert path.stat().st_size>1000
            if suffix=='.png':assert path.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
            else:
                rows=path.read_text().splitlines();assert len(rows)==122
                assert 'planet_residual_ppm' in rows[0] and 'flux_error_1sigma' in rows[0]
        await page.screenshot(path=str(output/'desktop.png'))
        docs=await page.evaluate('Bokeh.documents.length')
        await page.get_by_label('Transit',exact=True).select_option('1')
        await page.locator('#light-curves [data-plot-ready=true]').wait_for()
        assert await page.evaluate('Bokeh.documents.length')==docs
        assert any('orbit 1' in x['title'] for x in await page.evaluate(read))
        await page.set_viewport_size({'width':390,'height':844});await page.wait_for_timeout(300)
        assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
        await page.locator('#light-curves').scroll_into_view_if_needed()
        await page.screenshot(path=str(output/'mobile.png'),full_page=False)
        # Check the deployed bytes, version and public allowlist, not just a mock.
        for name,checksum in [('bokeh.min.js','560b2482526a773438695b14510cf719a485126334c560a044cb7061f791ce71'),('bokeh-api.min.js','427b57bdefaca5694d291951d5d01e9e4173fb236e05918d4ec0f2a861b053e5')]:
            response=await page.request.get(BASE+'/api/plots/bokeh/3.4.1/'+name)
            assert response.ok and hashlib.sha256(await response.body()).hexdigest()==checksum
        assert (await page.request.get(BASE+'/api/plots/bokeh/3.4.1/not-allowed.js')).status==404
        # Legacy loading must be retryable, then stop polling once recovered.
        recovered=data['results'][0]['result'].pop('review_curves')
        calls=[]
        async def recovery(route):
            calls.append(1)
            if len(calls)==1:await route.fulfill(status=503,json={'error':'Archive temporarily unavailable.'})
            elif len(calls)==2:await route.fulfill(status=202,json={'state':'preparing','retry_after':2})
            else:await route.fulfill(json={'state':'ready','review_curves':recovered})
        await page.route('**/api/moons/runs/'+RUN+'/curves',recovery)
        await page.reload()
        await page.get_by_text('Archive temporarily unavailable.',exact=True).wait_for()
        await page.locator('#light-curves').get_by_role('button',name='Retry',exact=True).click()
        await page.get_by_text('Loading light curve…',exact=True).wait_for()
        await page.locator('#light-curves [data-plot-ready=true]').wait_for()
        assert len(calls)==3
        # No-fit data must produce an observed-flux plot, no invented residuals.
        nofit=recovered['events'][0].copy()
        nofit.update(has_fit=False,has_moon=False,reason='Too few uncontaminated cadences.')
        nofit['points']=[[r[0],r[1],None,None,r[4],r[5]] for r in nofit['points']]
        recovered['events']=[nofit]
        await page.reload();await page.locator('#light-curves [data-plot-ready=true]').wait_for()
        assert len(await page.evaluate(read))==1
        assert await page.get_by_text('Too few uncontaminated cadences.',exact=True).count()==1
        async with page.expect_download() as download:
            await page.locator('#light-curves').get_by_role('button',name='CSV',exact=True).click()
        await (await download.value).save_as(output/'observations.csv')
        csv=(output/'observations.csv').read_text()
        assert 'model' not in csv and 'residual' not in csv and 'NaN' not in csv
        # A joint result retains its exomoon overlays when sector measurements
        # also exist; selecting the global timeline must not discard the model.
        data['results'][0]['result']['review_curves']=original_curves
        data['results'].append({'id':'c'*64,'stage':'measure','result':{'science':'test','inputs':[],
            'measurement':{'planet':{'epoch':100,'period':10},'events':data['results'][0]['result']['indicators']['events'][:2]}}})
        await page.reload();await page.locator('#light-curves [data-plot-ready=true]').wait_for()
        assert await page.get_by_label('Planet + fitted exomoon',exact=True).count()==1
        assert await page.get_by_label('Transit',exact=True).locator('option').count()==2
        assert not errors,errors
        assert not any('/contribute/poll' in url for url in requests)
        report={'bokeh':'3.4.1','linked_zoom':True,'poll_preserves_zoom':True,'model_and_residual_toggle':True,
            'png_csv_exports':True,'transit_switch_disposes_plot':True,'mobile_overflow':False,'browser_errors':errors,
            'legacy_retry_and_loading':True,'unfitted_observations':True}
        (output/'validation.json').write_text(json.dumps(report,indent=2));print(json.dumps(report),flush=True)
        await browser.close()

if __name__=='__main__':asyncio.run(main())
