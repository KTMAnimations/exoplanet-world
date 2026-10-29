"""Real browser pool, two Pyodide workers and fenced HTTP coordinator."""
import asyncio
import json
import os
from pathlib import Path
from playwright.async_api import async_playwright

ROOT=Path(__file__).resolve().parents[1]
BASE=os.environ.get('MOONS_UI_URL','http://127.0.0.1:3197')

async def main():
    output=ROOT/'output/playwright/moons-parallel';output.mkdir(parents=True,exist_ok=True)
    errors=[];assignments=[];polls=[];accepted=[];gate=asyncio.Event()
    async with async_playwright() as p:
        browser=await p.chromium.launch(channel='chrome',headless=True)
        context=await browser.new_context(viewport={'width':1440,'height':1100})
        await context.add_init_script("""Object.defineProperty(navigator,'deviceMemory',{get:()=>8});
Object.defineProperty(navigator,'hardwareConcurrency',{get:()=>8});
window.startedWorkers=0;const W=window.Worker;window.Worker=class extends W {constructor(...args){super(...args);window.startedWorkers++;}};""")
        # Only the local fixture's access screen is stubbed; all scientific
        # assignments, inputs, checkpoints and receipts use the real API.
        await context.route('**/api/discovery/access',lambda route:route.fulfill(json={'unlocked':True,'signed_in':True}))
        await context.route('**/api/auth/session',lambda route:route.fulfill(json={'user':{'id':'moons-local-test','name':'Local fixture'}}))
        async def intercept(route):
            request=route.request
            if '/inputs/' in request.url:
                await gate.wait()
                try:await route.continue_()
                except Exception:pass
                return
            if request.url.endswith('/poll'):
                body=request.post_data_json;polls.append(body)
                response=await route.fetch();value=await response.json()
                if response.status>=400:errors.append({'status':response.status,'body':value})
                if value.get('assignment'):assignments.append((body,value['assignment']))
                await route.fulfill(response=response);return
            if request.url.endswith('/results'):
                response=await route.fetch()
                if response.ok:accepted.append(await response.json())
                else:errors.append({'status':response.status,'body':await response.text()})
                await route.fulfill(response=response);return
            await route.continue_()
        await context.route('**/api/moons/contribute/**',intercept)
        page=await context.new_page();page.on('pageerror',lambda e:errors.append(str(e)))
        await page.goto(BASE+'/moons')
        await page.get_by_role('button',name='Contribute',exact=True).wait_for(timeout=60000)
        assert await page.evaluate('startedWorkers')==0
        await page.get_by_text('Resources',exact=True).click()
        await page.get_by_text('Up to 2 parallel tasks · 4 GiB total memory budget.',exact=True).wait_for()
        await page.get_by_role('button',name='Contribute',exact=True).click()
        async def until(predicate,seconds=180):
            end=asyncio.get_running_loop().time()+seconds
            while asyncio.get_running_loop().time()<end:
                if predicate():return
                await asyncio.sleep(.2)
            raise AssertionError({'assignments':len(assignments),'accepted':len(accepted),'errors':errors})
        await until(lambda:len(assignments)>=2)
        assert len({job['id'] for _,job in assignments[:2]})==2
        assert len({body['instance'] for body,_ in assignments[:2]})==1
        assert await page.evaluate('startedWorkers')==2
        await page.get_by_text('2 tasks running',exact=True).wait_for()
        await page.screenshot(path=str(output/'two-tasks-desktop.png'),full_page=True)
        await page.set_viewport_size({'width':390,'height':844})
        assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        await page.screenshot(path=str(output/'two-tasks-mobile.png'),full_page=True)
        other=await context.new_page();await other.goto(BASE+'/moons')
        await other.get_by_role('button',name='Contribute',exact=True).click()
        await other.get_by_text('Waiting for another tab…',exact=True).wait_for()
        assert await other.evaluate('startedWorkers')==0
        await until(lambda:any(len(body.get('work',[]))==2 for body in polls),seconds=30)
        gate.set()
        await until(lambda:len(accepted)>=3)
        assert any(len(body.get('work',[]))==2 for body in polls),'both leases must renew together'
        await other.get_by_role('button',name='Pause contribution',exact=True).click()
        await page.get_by_role('button',name='Pause contribution',exact=True).click()
        await page.get_by_role('button',name='Resume contribution',exact=True).wait_for(timeout=40000)
        state=await page.evaluate("fetch('/api/moons/contribute/status').then(r=>r.json())")
        assert not state['assignments'],state
        assert state['peer']['current_submitted']>=3
        ids=[job['id'] for _,job in assignments]
        assert len(ids)==len(set(ids)),'tasks must not be computed twice'
        assert not errors,errors
        report={'passed':True,'workers':2,'unique_assignments':len(ids),'accepted':len(accepted),'ordered_heartbeats':True,'pause_released_all':True,'other_tab_waited':True,'errors':errors}
        (output/'verification.json').write_text(json.dumps(report,indent=2));print(json.dumps(report),flush=True)
        await browser.close()

if __name__=='__main__':asyncio.run(main())
