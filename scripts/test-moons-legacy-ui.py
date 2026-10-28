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
        assert await page.get_by_label('Transit',exact=True).locator('option').count()==16
        timing=next(x for x in await page.evaluate(READ) if x['title'].startswith('Reference:'))
        assert timing['end']-timing['start'] < 600,timing
        assert timing['xstart'] < 1766 and timing['xend'] > 3599,timing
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
        await page.wait_for_function("""() => Bokeh.documents.flatMap(d=>Array.from(d.all_models)).some(m=>m.type==='Figure' && m.title.text.startsWith('Reference:') && m.y_range.end-m.y_range.start<600)""")
        options=await page.get_by_label('Transit',exact=True).locator('option').evaluate_all('(items)=>items.map(item=>item.value)')
        for index in range(16):
            await page.get_by_label('Transit',exact=True).select_option(options[index])
            await page.locator('#light-curves [data-plot-ready=true]').wait_for()
            await page.wait_for_function('(cycle) => Bokeh.documents.flatMap(d=>Array.from(d.all_models)).some(m=>m.type==="Figure" && m.title.text.includes("orbit "+cycle))',arg=int(options[index].split(':')[-1]))
            assert await page.evaluate('Bokeh.documents.length')==2
        assert 'Midpoint is weakly constrained.' in await page.locator('#light-curves').inner_text()
        # A real pointer click on an early timing point selects its light curve.
        await page.locator('#transits [data-plot-ready=true]').scroll_into_view_if_needed()
        point=await page.evaluate("""() => {
          const view=Object.values(Bokeh.index).find(v=>v.model.type==='Figure'&&v.model.title.text.startsWith('Reference:'));
          const renderer=view.model.renderers.find(r=>r.type==='GlyphRenderer'&&r.glyph.type==='Scatter');
          const d=renderer.data_source.data;
          return {x:view.frame.x_scale.compute(d.time[0]),y:view.frame.y_scale.compute(d.offset[0]),key:d.key[0],count:d.time.length};
        }""")
        assert point['count']==15
        box=await page.locator('#transits canvas').first.bounding_box()
        await page.mouse.click(box['x']+point['x'],box['y']+point['y'])
        await page.wait_for_function("""(key)=>document.querySelector('select[aria-label=\"Transit\"]').value===key""",arg=point['key'])
        await page.locator('#light-curves [data-plot-ready=true]').wait_for()
        assert await page.get_by_label('Previous transit',exact=True).is_disabled()
        await page.get_by_label('Next transit',exact=True).click()
        assert await page.get_by_label('Transit',exact=True).input_value()==options[1]
        await page.get_by_label('Previous transit',exact=True).click()
        assert await page.get_by_label('Transit',exact=True).input_value()==options[0]
        await page.locator('#light-curves [data-plot-ready=true]').wait_for()
        timing_chart=page.locator('#transits [data-plot-ready=true]')
        await timing_chart.scroll_into_view_if_needed()
        await timing_chart.get_by_role('button',name='Zoom',exact=True).click()
        box=await timing_chart.locator('canvas').first.bounding_box()
        await page.mouse.move(box['x']+box['width']*.3,box['y']+90)
        await page.mouse.down();await page.mouse.move(box['x']+box['width']*.65,box['y']+230,steps=12);await page.mouse.up()
        await page.wait_for_timeout(250)
        zoomed=next(x for x in await page.evaluate(READ) if x['title'].startswith('Reference:'))
        assert zoomed['xend']-zoomed['xstart'] < 1500
        await page.get_by_label('Next transit',exact=True).click()
        after=next(x for x in await page.evaluate(READ) if x['title'].startswith('Reference:'))
        assert (after['xstart'],after['xend'])==(zoomed['xstart'],zoomed['xend'])
        await timing_chart.get_by_role('button',name='Reset',exact=True).click()
        await page.locator('#transits').scroll_into_view_if_needed()
        await page.screenshot(path=str(output/'timeline-desktop.png'))
        await page.get_by_label('Transit',exact=True).select_option(options[0])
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
            assert actual==16,(row['id'],actual)
            report['legacy_runs'][row['id']]=actual
        assert RUN in report['legacy_runs']
        assert not errors,errors
        assert not any('/contribute/poll' in url for url in requests)
        report.update(url=BASE,all_transits_switch=True,flagged_toggle=True,all_sectors=True,click_selects_light_curve=True,previous_next=True,png_csv=True,mobile_overflow=False,browser_errors=errors)
        (output/'validation.json').write_text(json.dumps(report,indent=2));print(json.dumps(report),flush=True)
        await browser.close()

if __name__=='__main__':asyncio.run(main())
