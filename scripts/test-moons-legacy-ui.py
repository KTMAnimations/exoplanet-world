"""Read-only Chrome regression against the actual HD 219134 c legacy results.

MOONS_UI_URL selects a local server backed by the saved public results and
original task specifications, or the deployed site. Never starts a contributor.
"""
import asyncio
import json
import os
from pathlib import Path
from playwright.async_api import async_playwright

BASE=os.environ.get('MOONS_UI_URL','http://localhost:3111')
ROOT=Path(__file__).resolve().parents[1]
TARGET='c0e76816aae1e812a23990fe0db54dceb56a044bf8f011d03efa2222fa98f157'
RUN='6925558e55996bfdbc1eace440150c2b323c69b80ae9ac805f2f148ba21d46ae'
READ="""() => Bokeh.documents.flatMap(d=>Array.from(d.all_models)).filter(m=>m.type==='Figure').map(m=>({title:m.title.text,start:m.y_range.start,end:m.y_range.end, xstart:m.x_range.start,xend:m.x_range.end}))"""

async def main():
    output=ROOT/'output/playwright/moons-recovery';output.mkdir(parents=True,exist_ok=True)
    errors=[];requests=[];report={}
    async with async_playwright() as p:
        browser=await p.chromium.launch(channel='chrome',headless=True)
        page=await browser.new_page(viewport={'width':1440,'height':1100})
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.on('request',lambda r:requests.append(r.url))
        if 'localhost' in BASE:
            await page.route('**/api/moons/summary',lambda r:r.fulfill(json={'targets':1,'completed_contributions':5,'contributors_online':0,'storage':{'stored_bytes':0,'reserved_bytes':0,'limit_bytes':268435456}}))
        await page.goto(f'{BASE}/moons/{TARGET}/runs/{RUN}#light-curves')
        await page.locator('#light-curves [data-plot-ready=true]').wait_for(timeout=180000)
        await page.locator('#transits [data-plot-ready=true]').wait_for()
        assert await page.get_by_label('Transit',exact=True).locator('option').count()==4
        timing=next(x for x in await page.evaluate(READ) if x['title'].startswith('Reference:'))
        assert timing['end']-timing['start'] < 400,timing
        assert timing['start'] < -120 and timing['end'] > 65,timing
        report['default_timing_range_seconds']=[timing['start'],timing['end']]
        await page.locator('#light-curves').scroll_into_view_if_needed()
        await page.screenshot(path=str(output/'legacy-desktop.png'))
        chart=page.locator('#light-curves [data-plot-ready=true]')
        for kind in ('PNG','CSV'):
            async with page.expect_download() as download:
                await chart.get_by_role('button',name=kind,exact=True).click()
            result=await download.value;path=output/('legacy-plot.'+kind.lower());await result.save_as(path)
            assert path.stat().st_size>1000
        csv=(output/'legacy-plot.csv').read_text().splitlines()
        assert len(csv)>100 and 'planet_model' in csv[0]
        assert not any('planet_moon' in c for c in csv[0].split(','))
        await page.get_by_label('Show flagged measurements (1)',exact=True).check()
        await page.wait_for_function("""() => Bokeh.documents.flatMap(d=>Array.from(d.all_models)).some(m=>m.type==='Figure' && m.title.text.startsWith('Reference:') && m.y_range.end-m.y_range.start>10000)""")
        await page.get_by_label('Show flagged measurements (1)',exact=True).uncheck()
        await page.wait_for_function("""() => Bokeh.documents.flatMap(d=>Array.from(d.all_models)).some(m=>m.type==='Figure' && m.title.text.startsWith('Reference:') && m.y_range.end-m.y_range.start<400)""")
        for index in range(4):
            await page.get_by_label('Transit',exact=True).select_option(str(index))
            await page.locator('#light-curves [data-plot-ready=true]').wait_for()
            await page.wait_for_function('(cycle) => Bokeh.documents.flatMap(d=>Array.from(d.all_models)).some(m=>m.type==="Figure" && m.title.text.includes("orbit "+cycle))',arg=460+index)
            assert await page.evaluate('Bokeh.documents.length')==2
        assert 'Midpoint is weakly constrained.' in await page.locator('#light-curves').inner_text()
        await page.get_by_label('Transit',exact=True).select_option('0')
        await page.set_viewport_size({'width':390,'height':844})
        await page.locator('#light-curves [data-plot-ready=true]').wait_for()
        await page.wait_for_timeout(300)
        assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
        await page.locator('#light-curves').scroll_into_view_if_needed()
        await page.screenshot(path=str(output/'legacy-mobile.png'))
        response=await page.request.get(BASE+'/api/moons/targets/'+TARGET);detail=await response.json()
        report['legacy_runs']={}
        for row in detail['results']:
            if row['stage']!='measure' or row['result'].get('review_curves',{}).get('events'):continue
            await page.goto(f"{BASE}/moons/{TARGET}/runs/{row['id']}#light-curves")
            await page.locator('#light-curves [data-plot-ready=true]').wait_for(timeout=180000)
            expected=sum(e.get('midpoint_btjd') is not None for e in row['result']['measurement']['events'])
            actual=await page.get_by_label('Transit',exact=True).locator('option').count()
            assert actual==expected,(row['id'],actual,expected)
            report['legacy_runs'][row['id']]=actual
        assert RUN in report['legacy_runs']
        assert not errors,errors
        assert not any('/contribute/poll' in url for url in requests)
        report.update(url=BASE,all_transits_switch=True,flagged_toggle=True,png_csv=True,mobile_overflow=False,browser_errors=errors)
        (output/'validation.json').write_text(json.dumps(report,indent=2));print(json.dumps(report),flush=True)
        await browser.close()

if __name__=='__main__':asyncio.run(main())
