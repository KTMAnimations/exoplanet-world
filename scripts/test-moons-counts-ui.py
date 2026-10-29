"""Check current/history counts through a reset on an open, idle local page."""
import asyncio
import json
import os
from pathlib import Path
from playwright.async_api import async_playwright

ROOT=Path(__file__).resolve().parents[1]
BASE=os.environ.get('MOONS_UI_URL','http://localhost:3187')


async def main():
    if not BASE.startswith(('http://localhost:','http://127.0.0.1:')):raise ValueError('Local test only.')
    output=ROOT/'output/playwright/moons-counts';output.mkdir(parents=True,exist_ok=True)
    reset=False;fresh=False;errors=[];writes=[]
    rows=[{'id':str(index)*64,'target':'a'*64,'name':f'Previous planet {index}',
           'stage':'measure','completed_at':1000+index,'sector':17,'outcome':'measurements'} for index in range(1,10)]
    async def status(route):
        await route.fulfill(json={'peer':{'submitted':0 if fresh else 9,'current_submitted':0 if reset else 9,'active':False},
                                 'recent':[] if reset else rows,'previous':rows if reset and not fresh else [],'assignments':[]})
    async def summary(route):
        await route.fulfill(json={'targets':0 if fresh else 2,'completed_contributions':0 if fresh else 34,
            'current_completed_contributions':0 if fresh else 21 if reset else 34,'contributors_online':0,
            'storage':{'stored_bytes':0 if fresh else 61108460,'reserved_bytes':0,'limit_bytes':2147483648}})
    async def old_run(route):
        if fresh:return await route.fulfill(status=404,json={'error':'This Exomoons run was reset.'})
        await route.fulfill(json={'target':{'id':'a'*64,'name':'Old result planet','host':'Old host','tic':None,
            'parameters':{'pl_orbper':5},'coverage':{'state':'available','products':[]},'assessment':{'state':'limited-search'}},
            'tasks':[],'results':[],'previous_runs':[],'historical':False})
    async with async_playwright() as p:
        browser=await p.chromium.launch(channel='chrome',headless=True)
        page=await browser.new_page(viewport={'width':1440,'height':1100})
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.on('request',lambda request:writes.append(request.url) if request.method=='POST' else None)
        for path,value in [('auth/session',{'user':{'id':'local-test','name':'Local test'}}),
                ('discovery/access',{'unlocked':True,'signed_in':True}),('jobs',{'jobs':[]}),
                ('moons/targets?*',{'total':0,'targets':[]}),('moons/computers',{'enabled':True,'devices':[
                    {'id':'device','name':'Local computer','port':8765,'last_seen_at':'2026-10-28T00:00:00Z',
                     'moons':{'submitted':9,'current_submitted':5,'active':False,'tasks':0,'recent':rows[:5],'previous':rows[5:]}}]})]:
            await page.route('**/api/'+path,lambda route,request,*,value=value:route.fulfill(json=value))
        await page.route('**/api/moons/contribute/status',status)
        await page.route('**/api/moons/summary',summary)
        await page.route('**/api/moons/targets/'+('a'*64)+'?*',old_run)
        await page.route('**/api/moons/runs?*',lambda route:route.fulfill(json={'total':0,'runs':[]}))
        await page.goto(BASE+'/moons')
        counter=page.get_by_role('button',name='View completed tasks',exact=True).first
        await page.wait_for_function("[...document.querySelectorAll('button')].some(b=>b.getAttribute('aria-label')==='View completed tasks'&&b.textContent==='9')")
        assert await page.get_by_text('current tasks completed',exact=True).count()==1
        reset=True
        # The normal polling interval refreshes the idle browser without navigation.
        await page.wait_for_function("[...document.querySelectorAll('button')].some(b=>b.getAttribute('aria-label')==='View completed tasks'&&b.textContent==='0')",timeout=25000)
        assert await counter.inner_text()=='0'
        await page.get_by_text('Survey totals',exact=True).click()
        stats=page.get_by_label('Live survey totals')
        await page.wait_for_function("document.querySelector('[aria-label=\"Live survey totals\"]').textContent.includes('21')")
        assert '34' not in await stats.inner_text()
        assert 'current tasks completed · everyone' in await stats.inner_text()
        await page.get_by_role('button',name='9 earlier tasks',exact=True).click()
        section=page.get_by_role('region',name='Completed tasks')
        await section.get_by_role('heading',name='Earlier contributions').wait_for()
        assert await section.get_by_role('link').count()==9
        assert '/runs/' in await section.get_by_role('link').first.get_attribute('href')
        await page.screenshot(path=str(output/'desktop-history.png'),full_page=True)
        await counter.click()
        await section.get_by_text('No completed tasks yet.',exact=True).wait_for()
        await page.set_viewport_size({'width':390,'height':844})
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        await page.screenshot(path=str(output/'mobile-current.png'),full_page=True)
        await page.get_by_role('button',name='Local helper',exact=True).click()
        await page.wait_for_function("[...document.querySelectorAll('button')].some(b=>b.getAttribute('aria-label')==='View completed tasks'&&b.textContent==='5')")
        await page.get_by_role('button',name='4 earlier tasks',exact=True).click()
        assert await section.get_by_role('link').count()==4
        await page.get_by_role('button',name='This browser',exact=True).click()
        await page.goto(BASE+'/moons/'+('a'*64)+'/runs/'+('b'*64))
        await page.get_by_role('heading',name='Old result planet',exact=True).wait_for()
        fresh=True
        await page.get_by_text('This Exomoons run was reset.',exact=True).wait_for(timeout=25000)
        assert not await page.get_by_role('heading',name='Old result planet',exact=True).count()
        assert not await page.get_by_role('button',name='9 earlier tasks',exact=True).count()
        await page.goto(BASE+'/moons')
        await page.get_by_text('No planets with sufficient data yet.',exact=True).wait_for()
        await page.get_by_text('Survey totals',exact=True).click()
        assert 'planets with usable data' in await page.get_by_label('Live survey totals').inner_text()
        assert await counter.inner_text()=='0'
        await page.screenshot(path=str(output/'mobile-full-reset.png'),full_page=True)
        await page.get_by_role('button',name='Completed runs',exact=True).click()
        await page.get_by_text('No completed runs yet.',exact=True).wait_for()
        assert not errors,errors
        assert not writes,writes
        report={'reset_counter':[9,0],'current_survey_tasks':21,'earlier_browser_tasks':9,
                'helper_current_tasks':5,'helper_earlier_tasks':4,'idle_refresh':True,'mobile_overflow':False,
                'full_reset_clears_history':True,'deleted_run_clears_cached_page':True,'browser_errors':errors}
        (output/'validation.json').write_text(json.dumps(report,indent=2));print(json.dumps(report))
        await browser.close()


if __name__=='__main__':asyncio.run(main())
