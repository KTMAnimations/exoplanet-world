#!/usr/bin/env python3
"""Real Chromium contribution lifecycle test against an isolated local fixture.

Start scripts/fixtures/discovery-contribution-api.py with uvicorn on loopback,
EXOPLANET_WORLD_WORK_ROOT=/tmp/exoplanet-discovery-fixture-<name>, then start a
production web build with its worker URL, discovery-fixture-token and a test
session secret. This driver refuses non-loopback URLs. It never uses real users.
"""
import argparse
import asyncio
import base64
import inspect
import json
from pathlib import Path
import time
import urllib.request
from urllib.parse import urlparse
from playwright.async_api import async_playwright

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--base-url',default='http://localhost:3107')
parser.add_argument('--fixture-url',default='http://127.0.0.1:8107')
parser.add_argument('--output',type=Path,default=Path('output/discovery-contribution-browser'))
parser.add_argument('--mode',choices=['initial','recovery','ui','real','all'],default='all')
parser.add_argument('--chromium',default='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
args=parser.parse_args()
args.base_url=args.base_url.rstrip('/')
args.fixture_url=args.fixture_url.rstrip('/')
for url in (args.base_url,args.fixture_url):
    if urlparse(url).hostname not in {'localhost','127.0.0.1','::1'}:parser.error('Use isolated loopback servers only.')
args.output.mkdir(parents=True,exist_ok=True)


def fixture(path='/__test/state',post=False):
    request=urllib.request.Request(args.fixture_url+path,data=b'' if post else None)
    with urllib.request.urlopen(request,timeout=10) as response:return json.load(response)


async def until(check,timeout=90):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        value=check()
        if inspect.isawaitable(value):value=await value
        if value:return value
        await asyncio.sleep(.25)
    raise AssertionError('Timed out waiting for fixture condition')


async def peer_id(context):
    for cookie in await context.cookies():
        if cookie['name']=='exoplanet-discovery-contributor':
            body=cookie['value'].split('.')[0]
            return json.loads(base64.urlsafe_b64decode(body+'='*(-len(body)%4)))['id']


async def open_page(context,errors):
    page=await context.new_page()
    page.on('pageerror',lambda error:errors.append(str(error)))
    await page.goto(args.base_url+'/discover',wait_until='domcontentloaded')
    await page.get_by_role('heading',name='Unlock results',exact=True).wait_for(timeout=60000)
    await until(lambda:page.get_by_role('button',name='Contribute',exact=True).is_enabled())
    return page


async def initial(browser,report):
    fixture('/__test/add',post=True)
    a=await browser.new_context(viewport={'width':1360,'height':1000})
    b=await browser.new_context(viewport={'width':1280,'height':900})
    errors=[];gallery_requests=[];inputs_ready=asyncio.Event()
    async def hold_inputs(route):
        await inputs_ready.wait()
        await route.continue_()
    await a.route('**/api/discovery/contribute/inputs/**',hold_inputs)
    await b.route('**/api/discovery/contribute/inputs/**',hold_inputs)
    a.on('request',lambda request:gallery_requests.append(request.url) if '/api/gallery' in request.url else None)
    try:
        p1=await open_page(a,errors);p2=await open_page(b,errors)
        await p1.screenshot(path=str(args.output/'discover-public-desktop.png'),full_page=True)
        assert (await a.request.get(args.base_url+'/api/discovery/survey')).status==401
        assert (await a.request.post(args.base_url+'/api/discovery/contribute/survey',data={'action':'pause'},headers={'Origin':args.base_url})).status==404
        await p1.get_by_role('button',name='Contribute',exact=True).click()
        await p2.get_by_role('button',name='Contribute',exact=True).click()
        own_a=await until(lambda:peer_id(a));own_b=await until(lambda:peer_id(b))
        await until(lambda:len([j for j in fixture()['jobs'] if j.get('remote_execution',{}).get('owner') in {own_a,own_b}])==2,timeout=180)
        print('Two independent signed-out browsers claimed distinct assignments',flush=True)
        extra=await open_page(a,errors)
        await extra.get_by_role('button',name='Contribute',exact=True).click()
        await extra.get_by_role('button',name='Move contribution here',exact=True).wait_for(timeout=20000)
        await extra.close()
        print('A second tab cannot silently claim duplicate work',flush=True)
        inputs_ready.set()
        await p1.get_by_role('button',name='Pause contribution',exact=True).wait_for()
        await p1.screenshot(path=str(args.output/'discover-contributing-desktop.png'),full_page=True)
        await until(lambda:any(set(j.get('contribution_peers',[]))>={own_a,own_b} and j.get('browser_proposal') for j in fixture()['jobs']),timeout=180)
        print('Independent browser replicas reached a verification quorum',flush=True)
        for page in (p1,p2):
            await page.get_by_role('button',name='Pause contribution',exact=True).click()
            await page.get_by_role('button',name='Contribute',exact=True).wait_for()
        assert (await a.request.get(args.base_url+'/api/discovery/survey')).status==401
        assert not gallery_requests,'Discover unexpectedly fetched the unrelated gallery'
        mobile=await browser.new_context(viewport={'width':390,'height':844},is_mobile=True)
        try:
            pm=await open_page(mobile,errors)
            await pm.screenshot(path=str(args.output/'discover-public-mobile.png'),full_page=True)
            assert await pm.evaluate('document.documentElement.scrollWidth<=window.innerWidth')
        finally:await mobile.close()
        assert not errors,errors
        report['initial']={'private_results_denied':True,'independent_quorum':True,'second_tab_fenced':True,'mobile_no_overflow':True,'unrelated_gallery_requests':0,'page_errors':errors}
    finally:
        inputs_ready.set()
        await a.close();await b.close()


async def recovery(browser,report):
    fixture('/__test/recovery',post=True)
    a=await browser.new_context();b=await browser.new_context()
    errors=[];input_attempts=0;captured=[];interrupted=asyncio.Event()
    p1=await open_page(a,errors)
    async def interrupt_input(route):
        nonlocal input_attempts
        input_attempts+=1
        if input_attempts==1:await route.abort('internetdisconnected')
        else:await route.continue_()
    async def interrupt_upload(route):
        if not captured:
            captured.append({'url':route.request.url,'body':route.request.post_data_json})
            interrupted.set()
        await route.abort('internetdisconnected')
    await a.route('**/api/discovery/contribute/inputs/**',interrupt_input)
    await a.route('**/api/discovery/contribute/results/**',interrupt_upload)
    try:
        await p1.get_by_role('button',name='Contribute',exact=True).click()
        own_a=await until(lambda:peer_id(a))
        await asyncio.wait_for(interrupted.wait(),180)
        assert input_attempts>=2,'Failed download did not retry automatically'
        print('An interrupted input download recovered without another click',flush=True)
        await a.set_offline(True)
        job_id=urlparse(captured[0]['url']).path.rsplit('/',1)[-1]
        old_attempt=captured[0]['body']['attempt']
        fixture('/__test/expire',post=True)
        p2=await open_page(b,errors)
        async def hold_second_upload(route):await route.abort('internetdisconnected')
        await b.route('**/api/discovery/contribute/results/**',hold_second_upload)
        await p2.get_by_role('button',name='Contribute',exact=True).click()
        own_b=await until(lambda:peer_id(b))
        await until(lambda:any(j['id']==job_id and j.get('remote_execution',{}).get('owner')==own_b for j in fixture()['jobs']),timeout=180)
        await a.set_offline(False)
        stale=await a.request.post(captured[0]['url'],data=captured[0]['body'],headers={'Origin':args.base_url})
        assert stale.status==409,'A reassigned task accepted the old upload'
        await a.unroute('**/api/discovery/contribute/results/**',interrupt_upload)
        async def resumed():
            text=await p1.locator('[aria-labelledby="contribute-title"] [role="status"]').inner_text()
            return 'Searching for transit' in text or 'Waiting for the next' in text or 'Preparing the next' in text
        await until(resumed,timeout=90)
        print('Offline lease was reassigned; stale upload rejected; first browser resumed',flush=True)
        fixture('/__test/pause/true',post=True)
        await p1.get_by_text('The survey is paused. Your browser is waiting.',exact=True).wait_for(timeout=45000)
        await p2.get_by_text('The survey is paused. Your browser is waiting.',exact=True).wait_for(timeout=45000)
        fixture('/__test/pause/false',post=True)
        await until(resumed,timeout=90)
        print('Shared pause stopped computation and resume recovered the browser',flush=True)
        for page in (p1,p2):
            await page.get_by_role('button',name='Pause contribution',exact=True).click()
        assert not errors,errors
        report['recovery']={'input_retried_automatically':True,'expired_job':job_id,'expired_attempt':old_attempt,'late_upload_status':stale.status,'resumed_without_click':True,'shared_pause_resume':True,'page_errors':errors}
    finally:
        fixture('/__test/pause/false',post=True)
        await a.close();await b.close()


async def workspace_ui(browser,report):
    """Synthetic display fixtures only; access enforcement is tested separately."""
    context=await browser.new_context(viewport={'width':1360,'height':1000})
    errors=[];requests=[];unlocked=True
    statuses=[('review','clear','checked'),('review','not_evaluated','incomplete'),('concern','concern','checked'),('known','clear','checked')]
    entries=[]
    for index,(status,flux,catalog) in enumerate(statuses):
        signal={'tic':str(12301+index),'rank':1,'period_days':.823,'depth_ppm':4000.,'transits':7,
                'status':status,'flux_status':flux,'catalog_status':catalog,'reason':'Local event consistency needs review' if status=='concern' else 'Checks completed' if flux=='clear' else 'Stellar properties unavailable'}
        entries.append({'tic':signal['tic'],'sector':12,'job_id':f'00000000-0000-4000-8000-{index+1:012d}',
                        'state':'complete','signals':[signal],'message':'Search complete','completed_at':1792770000,'errors':{}})
    survey={'state':'running','enabled':True,'message':'Searching public observations','screened':4,'errors':0,'cycle':1,
            'page':1,'results_page':1,'has_more':False,'total':4,'entries':entries,
            'counts':dict(shortlist=1,incomplete=1,screened=1,reported=1),'monitoring_count':2}
    async def serve(route):
        nonlocal unlocked
        path=urlparse(route.request.url).path
        if path.startswith('/api/discovery/contribute/'):
            await route.continue_();return
        requests.append(route.request.url)
        if path=='/api/auth/session':payload={'user':{'id':'00000000-0000-4000-8000-000000000123','observerCode':'TEST'}}
        elif path=='/api/jobs':payload={'jobs':[]}
        elif path=='/api/discovery/access':
            if route.request.method=='DELETE':unlocked=False
            payload={'signed_in':True,'unlocked':unlocked}
        elif path=='/api/discovery/computers':payload={'enabled':False,'computers':[]}
        elif path=='/api/discovery/survey':payload=survey
        elif path=='/api/discovery/second-look':payload={'state':'empty','rules':[]}
        elif path.startswith('/api/discovery/jobs/'):
            candidate={'rank':1,'period_days':.823,'epoch_btjd':1600.2,'epoch_bjd_tdb':2458600.2,
                       'duration_hours':1.68,'depth_ppm':4000.,'depth_error_ppm':100.,'snr':40.,'search_snr':40.,
                       'transits':7,'flags':[],'matches':[],'folded':[],'events':[],'sectors':[],
                       'vetting':{'status':'clear','reason':'All measured flux tests passed','checks':[]},'figures':[]}
            result={'tic':'12301','candidates':[candidate],'cadences':1728,'products':[],'figures':[],
                    'figure_state':'deferred','known':{'signals':[],'checks':[{'source':'SYNTHETIC UI TEST','status':'checked','url':'https://example.org'}],
                    'exofop_url':'https://example.org','tce_url':'https://example.org'},'algorithm':'SYNTHETIC UI TEST',
                    'quality_rejected':0,'time_system':'BTJD'}
            payload={'id':entries[0]['job_id'],'state':'complete','targets':['12301'],'sectors':[12],
                     'source':'auto','saved':{},'results':[result],'progress':100,'message':'Search complete'}
        else:
            await route.continue_();return
        await route.fulfill(status=200,json=payload)
    await context.route('**/api/**',serve)
    try:
        page=await context.new_page();page.on('pageerror',lambda error:errors.append(str(error)))
        await page.goto(args.base_url+'/discover?tess=survey',wait_until='domcontentloaded')
        await page.get_by_role('cell',name='TIC 12301',exact=False).wait_for()
        for label,tic in [('Awaiting evidence','12302'),('Flagged','12303'),('Catalog matches','12304'),('Ready to inspect','12301')]:
            await page.get_by_role('button',name=label+'1',exact=True).click()
            await page.get_by_role('cell',name='TIC '+tic,exact=False).wait_for()
            assert await page.get_by_role('row').count()==2,'Result groups unexpectedly overlap'
        assert any('view=incomplete' in url for url in requests)
        await page.screenshot(path=str(args.output/'discover-results-desktop.png'),full_page=True)
        await page.set_viewport_size({'width':390,'height':844})
        await page.screenshot(path=str(args.output/'discover-results-mobile.png'),full_page=True)
        assert await page.evaluate('document.documentElement.scrollWidth<=window.innerWidth')
        await page.get_by_role('link',name='Inspect',exact=False).first.click()
        await page.get_by_role('heading',name='Evidence checks',exact=True).wait_for()
        await page.screenshot(path=str(args.output/'discover-evidence-mobile.png'),full_page=True)
        assert await page.evaluate('document.documentElement.scrollWidth<=window.innerWidth')
        await page.get_by_role('link',name='Back to Discover',exact=True).click()
        await page.get_by_role('button',name='Contribute',exact=True).click()
        await page.get_by_role('button',name='Pause contribution',exact=True).wait_for()
        await page.screenshot(path=str(args.output/'discover-before-lock.png'),full_page=True)
        (args.output/'discover-before-lock.html').write_text(await page.content())
        await page.get_by_role('button',name='Lock',exact=True).click()
        await page.get_by_role('heading',name='Unlock results',exact=True).wait_for()
        assert await page.get_by_role('button',name='Pause contribution',exact=True).is_visible()
        await page.get_by_role('button',name='Pause contribution',exact=True).click()
        assert not errors,errors
        report['workspace_ui']={'synthetic_display_data':True,'disjoint_result_groups':True,
                                'evidence_view':True,'mobile_no_overflow':True,'lock_preserves_contribution':True,'page_errors':errors}
        print('Result groups, mobile evidence and locking while contributing passed',flush=True)
    finally:await context.close()


async def real_quorum(browser,report):
    jobs=set(fixture('/__test/real',post=True)['jobs'])
    a=await browser.new_context();b=await browser.new_context();errors=[]
    try:
        pages=[await open_page(context,errors) for context in (a,b)]
        for page in pages:await page.get_by_role('button',name='Contribute',exact=True).click()
        peers={await until(lambda:peer_id(a)),await until(lambda:peer_id(b))}
        def completed():
            rows=[job for job in fixture()['jobs'] if job['id'] in jobs]
            return len(rows)==len(jobs) and all(job.get('browser_proposal') and set(job.get('contribution_peers',[]))==peers for job in rows)
        await until(completed,timeout=600)
        for page in pages:await page.get_by_role('button',name='Pause contribution',exact=True).click()
        assert not errors,errors
        report['real_quorum']={'jobs':sorted(jobs),'independent_contexts':2,'every_case_paired':True,'page_errors':errors}
        print(f'Two independent Chromium contexts completed all {len(jobs)} real TESS cases',flush=True)
    finally:await a.close();await b.close()


async def main():
    report={}
    async with async_playwright() as playwright:
        browser=await playwright.chromium.launch(executable_path=args.chromium,headless=True)
        try:
            if args.mode in {'initial','all'}:await initial(browser,report)
            if args.mode in {'recovery','all'}:await recovery(browser,report)
            if args.mode in {'ui','all'}:await workspace_ui(browser,report)
            if args.mode=='real':await real_quorum(browser,report)
        except Exception as error:
            report['failure']={'type':type(error).__name__,'message':str(error)}
            raise
        finally:
            await browser.close()
            (args.output/'results.json').write_text(json.dumps(report,indent=2)+'\n')


if __name__=='__main__':asyncio.run(main())
