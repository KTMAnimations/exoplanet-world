"""Internal Moons HTTP boundary; the web proxy owns signed contributor IDs."""
from __future__ import annotations

import asyncio
import re
import time
from typing import Literal
from uuid import UUID

from fastapi import APIRouter,Depends,HTTPException,Request,Response,Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel,ConfigDict,Field

from .store import Conflict,CapacityError,key,CHECKPOINT_BYTES,RESULT_BYTES,canonical
from .engine import CAPABILITY,JOINT_CAPABILITY
from .archive import ArchiveError


class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid')


class Capacity(Strict):
    memory_bytes:int=Field(ge=256*1024**2,le=64*1024**3)
    input_bytes:int=Field(ge=16*1024**2,le=1024**3)
    slots:int=Field(default=1,ge=1,le=8)
    joint_fits:bool=False
    task_memory_bytes:int|None=Field(default=None,ge=256*1024**2,le=64*1024**3)


class Work(Strict):
    id:str=Field(pattern=r'^[a-f0-9]{64}$')
    attempt:UUID
    progress:float=Field(default=0,ge=0,le=100,allow_inf_nan=False)


class Poll(Strict):
    instance:UUID
    sequence:int=Field(ge=0,le=2**53-1)
    action:Literal['start','heartbeat','pause']='heartbeat'
    capacity:Capacity|None=None
    science:str|None=Field(default=None,pattern=r'^[a-f0-9]{64}$')
    work:list[Work]=Field(default_factory=list,max_length=8)
    ready:bool=False
    takeover:bool=False


class Submission(Strict):
    instance:UUID
    attempt:UUID
    result:dict


class Checkpoint(Strict):
    instance:UUID
    attempt:UUID
    revision:int=Field(ge=0,le=2**53-1)
    data:dict


class Release(Strict):
    instance:UUID
    attempt:UUID
    error:str=Field(default='',max_length=1000)
    retry_after:float=Field(default=10,ge=0,le=86400,allow_inf_nan=False)


def byte_range(value,size):
    if not value:return 0,size-1,False
    match=re.fullmatch(r'bytes=(\d*)-(\d*)',value)
    if not match or not any(match.groups()):
        raise HTTPException(416,'Unsupported byte range.',headers={'Content-Range':f'bytes */{size}'})
    first,last=match.groups()
    if not first:
        length=int(last)
        start=max(0,size-length);end=size-1
    else:
        start=int(first);end=min(size-1,int(last)) if last else size-1
    if start<0 or start>=size or end<start:
        raise HTTPException(416,'Byte range is outside this input.',headers={'Content-Range':f'bytes */{size}'})
    return start,end,True


class PinnedResponse(StreamingResponse):
    """Always close the file and transfer pin, including client disconnects."""
    def __init__(self,source,context,metadata,renew,start,end,partial):
        self.context=context
        source.seek(start)
        async def chunks():
            remaining=end-start+1;checked=time.monotonic()
            while remaining:
                if time.monotonic()-checked>20:
                    await asyncio.to_thread(renew);checked=time.monotonic()
                value=await asyncio.to_thread(source.read,min(128*1024,remaining))
                if not value:raise OSError('The cached input ended before its recorded size.')
                remaining-=len(value)
                yield value
        headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff',
                 'Content-Length':str(end-start+1),'Accept-Ranges':'bytes',
                 'ETag':'"'+metadata['sha256']+'"','X-Moons-SHA256':metadata['sha256']}
        if partial:headers['Content-Range']=f'bytes {start}-{end}/{metadata["bytes"]}'
        super().__init__(chunks(),status_code=206 if partial else 200,
                         media_type='application/octet-stream',headers=headers)

    async def __call__(self,scope,receive,send):
        try:await super().__call__(scope,receive,send)
        finally:await asyncio.to_thread(self.context.__exit__,None,None,None)


def router(manager,authorize):
    def private(response:Response):
        response.headers['Cache-Control']='private, no-store'
    api=APIRouter(prefix='/moons',dependencies=[Depends(authorize),Depends(private)])
    def call(operation):
        try:return operation()
        except Conflict as error:raise HTTPException(409,str(error)) from None
        except CapacityError as error:raise HTTPException(429,str(error),headers={'Retry-After':'10'}) from None
        except ArchiveError as error:raise HTTPException(503,str(error),headers={'Retry-After':'15'}) from None
        except KeyError:raise HTTPException(404,'This Moons record was not found.') from None
        except FileNotFoundError:raise HTTPException(409,'This reproducible input is being prepared again.') from None
        except (ValueError,TypeError) as error:raise HTTPException(422,str(error)) from None

    @api.get('/summary')
    def summary():return call(manager.summary)

    @api.get('/targets')
    def targets(search:str='',offset:int=0,limit:int=30,view:str='all'):
        page=call(lambda:manager.store.targets(search=search,offset=offset,limit=limit,view=view,qualified_only=True))
        return {'total':page['total'],'targets':[{name:target.get(name) for name in
            ('id','name','host','tic','kepid','parameters','assessment','eligibility')}|{'coverage':{
                'state':target.get('coverage',{}).get('state'),
                'sectors':len(target.get('coverage',{}).get('products',[])),
                'reason':target.get('coverage',{}).get('reason')}} for target in page['targets']]}

    @api.get('/targets/{target}')
    def detail(target:str,run:str|None=None):return call(lambda:manager.detail(key(target),run=run))

    @api.get('/runs')
    def runs(search:str='',offset:int=0,limit:int=30):
        return call(lambda:manager.store.completed_runs(search=search,offset=offset,limit=limit))

    @api.get('/runs/{run}/curves')
    def curves(run:str,response:Response,cycle:int|None=Query(default=None,ge=-10_000_000,le=10_000_000)):
        result=call(lambda:manager.plots.request(key(run),cycle))
        if result['state']=='preparing':
            response.status_code=202
            response.headers['Retry-After']='2'
        return result

    @api.post('/targets/{target}/prioritize')
    def prioritize(target:str):
        call(lambda:manager.request_target(key(target)))
        return {'queued':True,'message':'Coverage will be checked shortly. Light curves download only when assigned.'}

    @api.get('/contribute/{peer}')
    def status(peer:UUID):
        return {'peer':manager.store.peer_summary(str(peer)),'science':manager.science,
                'recent':manager.store.recent_results(str(peer)),
                'previous':manager.store.recent_results(str(peer),historical=True),
                'assignments':[{name:item[name] for name in ('id','attempt','expires','progress')}
                    for item in manager.store.assignments(str(peer),manager.store.peer_summary(str(peer)).get('instance') or str(peer))],
                'poll_seconds':10}

    @api.post('/contribute/{peer}/poll')
    def poll(peer:UUID,body:Poll):
        peer=str(peer);instance=str(body.instance)
        if body.action!='pause' and body.science!=manager.science:
            raise HTTPException(409,'Reload the scientific runner to use the current Moons version.')
        if body.action=='start':
            if body.capacity is None:raise HTTPException(422,'Choose this computer’s resource allowance first.')
            capacity=body.capacity.model_dump();joint=capacity.pop('joint_fits');capacity.pop('task_memory_bytes')
            call(lambda:manager.store.register(peer,instance,sequence=body.sequence,
                capabilities=[CAPABILITY,JOINT_CAPABILITY] if joint else [CAPABILITY],
                takeover=body.takeover,**capacity))
        elif body.action=='pause':
            call(lambda:manager.store.pause(peer,instance,sequence=body.sequence))
        else:
            call(lambda:manager.store.heartbeat(peer,instance,sequence=body.sequence,
                                               work=[item.model_dump(mode='json') for item in body.work]))
        assignment=call(lambda:manager.claim(peer,instance,maximum_task_memory=body.capacity.task_memory_bytes if body.capacity else None)) if body.ready and body.action!='pause' else None
        # Full checkpoints are returned once at acquisition, never on every
        # heartbeat. Explicit restart can recover a still-owned assignment.
        if body.action=='start' and assignment is None:
            owned=manager.store.assignments(peer,instance)
            assignment=owned[0] if owned else None
        return {'peer':manager.store.peer_summary(peer),'assignment':assignment,'science':manager.science,
                'recent':manager.store.recent_results(peer),'previous':manager.store.recent_results(peer,historical=True),'poll_seconds':10}

    @api.get('/contribute/{peer}/tasks/{task}/context/{parent}')
    def context(peer:UUID,task:str,parent:str,instance:UUID,attempt:UUID):
        return call(lambda:manager.context(key(task),str(peer),str(instance),str(attempt),key(parent)))

    @api.get('/contribute/{peer}/tasks/{task}/inputs/{identifier}')
    def inputs(request:Request,response:Response,peer:UUID,task:str,identifier:str,instance:UUID,attempt:UUID,prepare:Literal['async']|None=None):
        prepared=call(lambda:manager.input(key(task),str(peer),str(instance),str(attempt),key(identifier),background=prepare=='async'))
        if prepared['state']=='preparing':
            response.status_code=202
            response.headers['Retry-After']=str(prepared['retry_after'])
            return prepared
        context=manager.cache.open(identifier)
        source,metadata,renew=call(context.__enter__)
        try:
            requested=request.headers.get('range')
            if request.headers.get('if-range') not in (None,'"'+metadata['sha256']+'"'):requested=None
            start,end,partial=byte_range(requested,metadata['bytes'])
            return PinnedResponse(source,context,metadata,renew,start,end,partial)
        except BaseException:
            context.__exit__(None,None,None);raise

    @api.post('/contribute/{peer}/tasks/{task}/checkpoint')
    def checkpoint(peer:UUID,task:str,body:Checkpoint):
        call(lambda:canonical(body.data,CHECKPOINT_BYTES))
        call(lambda:manager.checkpoint(key(task),str(peer),str(body.instance),str(body.attempt),
                                             revision=body.revision,data=body.data))
        return {'saved':True,'revision':body.revision}

    @api.post('/contribute/{peer}/tasks/{task}/results')
    def result(peer:UUID,task:str,body:Submission):
        return call(lambda:manager.publish(key(task),str(peer),str(body.instance),str(body.attempt),body.result))

    @api.post('/contribute/{peer}/tasks/{task}/release')
    def release(peer:UUID,task:str,body:Release):
        call(lambda:manager.store.release(key(task),str(peer),str(body.instance),str(body.attempt),
                                          error=body.error,retry_after=body.retry_after))
        return {'released':True}

    return api
