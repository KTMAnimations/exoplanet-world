from __future__ import annotations

import re
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .archive import ArchiveError


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Search(Strict):
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    ra: float = Field(ge=0, lt=360)
    dec: float = Field(ge=-75, le=75)


class Create(Strict):
    dataset: str | None = Field(default=None, min_length=1, max_length=90, pattern=r"^[A-Za-z0-9_-]+$")
    search: Search | None = None
    survey: Literal[True] | None = None
    rubin: Literal[True] | None = None
    ztf: str | None = Field(default=None,min_length=1,max_length=30)
    execution: Literal['server','browser'] = 'browser'

    @model_validator(mode="after")
    def one_source(self):
        if sum(value is not None for value in (self.dataset, self.search, self.survey, self.rubin, self.ztf)) != 1:
            raise ValueError("Choose an archive survey, image field or archive sequence")
        return self


class Action(Strict):
    action: Literal["cancel", "retry", "continue", "load", "skip", "next", "heartbeat"]
    reason: str | None = Field(default=None,max_length=500)
    stream: bool = False
    discovery: bool = False
    visual: bool = False


class FollowupAction(Strict):
    action: Literal['retry', 'cancel', 'load']
    stream: bool = False


class DeviceResult(Strict):
    packet_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    result: dict
    images: dict = Field(default_factory=dict)


class DeviceFailure(Strict):
    packet_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    message: str = Field(max_length=500)
    field_manifest: dict


class Review(Strict):
    decision: Literal["keep", "artifact", "unsure", "unreviewed"]
    observer_code: str = Field(pattern=r"^[A-Z0-9]{1,10}$")
    reviewer_id: UUID


class Mark(Strict):
    index: int = Field(ge=0,le=7)
    x: float = Field(ge=0,le=1)
    y: float = Field(ge=0,le=1)


class Flag(Review):
    decision: Literal['keep','artifact','unsure','unreviewed']
    marks: list[Mark] = Field(min_length=2,max_length=8)
    excluded_frames: list[int] | None = Field(default=None,max_length=8)
    reanalyze: bool = False
    target: str | None = Field(default=None,max_length=40,pattern=r"^[A-Za-z0-9 _./()'-]+$")


class Measurer(Strict):
    name: str = Field(min_length=2,max_length=80)
    consent: bool
    observer_code: str = Field(pattern=r"^[A-Z0-9]{1,10}$")


class ObjectKey(Strict):
    key: str = Field(pattern=r'^(known|track|flag)-[A-Za-z0-9_.-]{1,60}$')


class Approval(ObjectKey):
    approved: bool


class BatchAction(Strict):
    action: Literal['update','submitted','accepted','rejected','reopen']
    submission_id: str | None = Field(default=None,max_length=60,pattern=r'^[A-Za-z0-9_.:-]+$')
    observers: list[str] | None = Field(default=None,max_length=30)
    submitter: str | None = Field(default=None,max_length=80)


class ZtfMark(Strict):
    x: float = Field(ge=0,le=1)
    y: float = Field(ge=0,le=1)


class ZtfFinish(Strict):
    observer_code: str = Field(pattern=r"^[A-Z0-9]{1,10}$")
    reviewer_id: UUID


class RunOpen(Strict):
    finding_id: str | None = Field(default=None,pattern=r'^[a-f0-9]{20}$')


class Timing(Strict):
    seconds: float | None = Field(default=None, ge=0, lt=86400)
    download_seconds: float | None = Field(default=None, ge=0, lt=86400)
    analysis_seconds: float | None = Field(default=None, ge=0, lt=86400)
    catalog_seconds: float | None = Field(default=None, ge=0, lt=86400)
    upload_seconds: float | None = Field(default=None, ge=0, lt=86400)
    startup_seconds: float | None = Field(default=None, ge=0, lt=86400)


class AutoClaim(Strict):
    runtime: Literal['browser', 'native']
    implementation_sha256: dict[str, str] | None = None


class AutoResult(DeviceResult):
    timing: Timing | None = None


class AutoFailure(Strict):
    packet_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    message: str = Field(max_length=500)
    kind: Literal['field', 'transient']
    field_manifest: dict | None = None
    timing: Timing | None = None


class FlagResult(Strict):
    analysis_revision: int = Field(default=0,ge=0)
    packet_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    method_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    result: dict


def router(manager, authorize):
    def private(response: Response):
        response.headers["Cache-Control"] = "private, no-store"
    api = APIRouter(prefix="/asteroids/{owner}", dependencies=[Depends(authorize), Depends(private)])

    def call(fn):
        try:
            return fn()
        except ArchiveError as exc:
            raise HTTPException(404 if "not found" in str(exc) else 422, detail=str(exc)) from None

    def contributor(key, packet=None):
        from .autonomous import KEY
        if not KEY.fullmatch(key) or (packet is not None and not re.fullmatch(r'[a-f0-9]{20}', packet)):
            raise HTTPException(404, detail='Contributor not found')

    def automatic(fn):
        from .autonomous import Outdated
        def guarded():
            try:
                return fn()
            except Outdated as exc:
                raise HTTPException(409, detail=str(exc)) from None
        return call(guarded)

    def track_id(track):
        if not re.fullmatch(r"[a-f0-9]{20}", track):
            raise HTTPException(404, detail="Candidate not found")
        return track

    # Unattended contributors: one browser or one helper worker slot per key.
    @api.get('/auto')
    def auto_summary(owner: UUID):
        return manager.autonomous.summary(str(owner))

    @api.post('/auto/{key}/claim')
    def auto_claim(owner: UUID, key: str, request: AutoClaim):
        contributor(key)
        return automatic(lambda: manager.autonomous.claim(str(owner), key, request.runtime, request.implementation_sha256))

    @api.post('/auto/{key}/heartbeat')
    def auto_heartbeat(owner: UUID, key: str):
        contributor(key)
        return automatic(lambda: manager.autonomous.heartbeat(str(owner), key))

    @api.post('/auto/{key}/release')
    def auto_release(owner: UUID, key: str):
        contributor(key)
        return automatic(lambda: manager.autonomous.release(str(owner), key))

    @api.get('/auto/{key}/fields/{identity}/sources/{slot}')
    def auto_source(owner: UUID, key: str, identity: str, slot: int):
        from .device import source
        contributor(key, identity)
        return automatic(lambda: source(manager, manager.autonomous.directory(str(owner), key, identity), identity, slot))

    @api.get('/auto/{key}/fields/{identity}/files/{slot}')
    def auto_file(owner: UUID, key: str, identity: str, slot: int):
        from .device import asset
        contributor(key, identity)
        path = automatic(lambda: asset(manager.autonomous.directory(str(owner), key, identity), identity, slot))
        return FileResponse(path, media_type='application/gzip', headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})

    @api.get('/auto/{key}/fields/{identity}/known/{row}')
    def auto_known(owner: UUID, key: str, identity: str, row: int):
        from .device import catalog
        contributor(key, identity)
        return automatic(lambda: catalog(manager.autonomous.directory(str(owner), key, identity), identity, row))

    @api.post('/auto/{key}/fields/{identity}/result')
    def auto_result(owner: UUID, key: str, identity: str, request: AutoResult):
        contributor(key, identity)
        submission = request.model_dump(exclude={'timing'})
        timing = request.timing.model_dump(exclude_none=True) if request.timing else None
        return automatic(lambda: manager.autonomous.result(str(owner), key, identity, submission, timing))

    @api.post('/auto/{key}/fields/{identity}/failure')
    def auto_failure(owner: UUID, key: str, identity: str, request: AutoFailure):
        contributor(key, identity)
        timing = request.timing.model_dump(exclude_none=True) if request.timing else None
        return automatic(lambda: manager.autonomous.failure(str(owner), key, identity, request.packet_sha256, request.message,
                                                            request.kind, request.field_manifest, timing))

    @api.get("/catalog")
    def catalog(owner: UUID):
        from .rubin_search import access
        return {**manager.catalog(), "benchmark": manager.benchmark(), "rubin": access(str(owner))}

    @api.get("/jobs")
    def jobs(owner: UUID):
        return {"items": manager.jobs(str(owner))}

    @api.get('/runs')
    def runs(owner: UUID):
        from .runs import listing
        return call(lambda:listing(manager,str(owner)))

    @api.post('/runs/{run}/open')
    def open_run(owner: UUID,run: str,request: RunOpen = RunOpen()):
        from .runs import open_run
        with manager.lock:return call(lambda:open_run(manager,str(owner),run,request.finding_id))

    @api.post('/jobs/{job}/device/{identity}/run')
    def register_run(owner: UUID,job: UUID,identity: str):
        from .device import packet
        from .runs import register,visit
        path=manager.directory(str(owner),str(job))
        with manager.lock:
            key=call(lambda:register(manager,path,packet(path,identity)))
            if key:visit(manager,str(owner),key)
            return {'run_id':key}

    @api.get('/jobs/{job}/device/{identity}/preliminary')
    def preliminary_get(owner: UUID,job: UUID,identity: str):
        from .preliminary import get
        return call(lambda:get(manager.directory(str(owner),str(job)),identity))

    @api.post('/jobs/{job}/device/{identity}/preliminary')
    def preliminary_start(owner: UUID,job: UUID,identity: str):
        from .preliminary import start
        return call(lambda:start(manager.directory(str(owner),str(job)),identity))

    @api.post('/jobs/{job}/device/{identity}/preliminary/result')
    def preliminary_result(owner: UUID,job: UUID,identity: str,request: dict):
        from .preliminary import save
        return call(lambda:save(manager.directory(str(owner),str(job)),identity,request))

    @api.get('/objects')
    def objects(owner: UUID):
        from .objects import listing
        return {'items':call(lambda:listing(manager,str(owner)))}

    @api.get('/objects/{key}')
    def object_detail(owner: UUID,key: str):
        from .objects import KEY,detail
        if not KEY.fullmatch(key):raise HTTPException(404,detail='Object not found')
        return call(lambda:detail(manager,str(owner),key))

    @api.get('/reports')
    def reports(owner: UUID):
        from .reports import listing
        return call(lambda:listing(manager,str(owner)))

    @api.get('/measurer')
    def measurer_record(owner: UUID):
        from .reports import measurer
        return {'measurer': measurer(manager,str(owner))}

    @api.post('/measurer')
    def measurer(owner: UUID,request: Measurer):
        from .reports import save_measurer
        return call(lambda:save_measurer(manager,str(owner),request.name,request.consent,request.observer_code))

    @api.post('/reports/approve')
    def approve(owner: UUID,request: Approval):
        from .reports import approve as approve_object
        with manager.lock:return call(lambda:approve_object(manager,str(owner),request.key,request.approved))

    @api.post('/reports/check')
    def mpc_check(owner: UUID,request: ObjectKey):
        from .reports import check
        return call(lambda:check(manager,str(owner),request.key))

    @api.post('/reports/batches')
    def create_batch(owner: UUID):
        from .reports import create_batch as create
        with manager.lock:return call(lambda:create(manager,str(owner)))

    @api.post('/reports/batches/{identifier}')
    def update_batch(owner: UUID,identifier: str,request: BatchAction):
        from .reports import update_batch as update
        with manager.lock:return call(lambda:update(manager,str(owner),identifier,request.action,request.submission_id,request.observers,request.submitter))

    @api.get('/reports/batches/{identifier}/ades')
    def batch_ades(owner: UUID,identifier: str):
        from .ades import document
        from .reports import batch_entries
        value,entries=call(lambda:batch_entries(manager,str(owner),identifier))
        return Response(call(lambda:document(value,entries)),media_type='application/xml',
                        headers={'Content-Disposition':f'attachment; filename="exoplanet-world-asteroids-{identifier}.xml"','Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})

    @api.get('/history')
    def history(owner: UUID):
        from .history import history as load_history
        return call(lambda: load_history(manager, str(owner)))

    @api.get('/findings')
    def findings(owner: UUID):
        from .findings import listing
        return {'items':call(lambda:listing(manager,str(owner)))}

    @api.post('/jobs/{job}/device/{identity}/flags')
    def flag(owner: UUID, job: UUID, identity: str, request: Flag):
        from .findings import save
        from .reports import require_measurer
        call(lambda: require_measurer(manager,str(owner),'saving a measurement'))
        with manager.lock:
            return call(lambda:save(manager,manager.directory(str(owner),str(job)),identity,[m.model_dump() for m in request.marks],request.decision,request.observer_code,str(request.reviewer_id),request.excluded_frames,request.reanalyze,request.target))

    @api.post('/jobs/{job}/device/{identity}/flags/{flag}/result')
    def flag_result(owner: UUID, job: UUID, identity: str, flag: str, request: FlagResult):
        from .findings import complete
        with manager.lock:
            return call(lambda:complete(manager,manager.directory(str(owner),str(job)),identity,flag,request.model_dump()))

    @api.get('/jobs/{job}/ztf/measurements')
    def ztf_measurements(owner: UUID, job: UUID):
        from .ztf_review import measurements
        return call(lambda: measurements(manager.directory(str(owner),str(job))))

    @api.get('/jobs/{job}/ztf/{image}/preview')
    def ztf_preview(owner: UUID, job: UUID, image: str):
        from .ztf_review import preview
        file = call(lambda: preview(manager.directory(str(owner),str(job)),image))
        return FileResponse(file, media_type='image/png', headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})

    @api.post('/jobs/{job}/ztf/{image}/measure')
    def ztf_measure(owner: UUID, job: UUID, image: str, request: ZtfMark):
        from .ztf_review import measure
        with manager.lock: return call(lambda: measure(manager.directory(str(owner),str(job)),image,request.x,request.y))

    @api.post('/jobs/{job}/ztf/{image}/skip')
    def ztf_skip(owner: UUID, job: UUID, image: str):
        from .ztf_review import skip
        with manager.lock: return call(lambda: skip(manager.directory(str(owner),str(job)),image))

    @api.post('/jobs/{job}/ztf/finish')
    def ztf_finish(owner: UUID, job: UUID, request: ZtfFinish):
        from .ztf_review import finish
        from .reports import require_measurer
        if str(request.reviewer_id) != str(owner): raise HTTPException(422, detail='The reviewer must own this workspace')
        call(lambda: require_measurer(manager,str(owner),'saving measurements'))
        with manager.lock: return call(lambda: finish(manager.directory(str(owner),str(job)),request.observer_code,str(request.reviewer_id)))

    @api.get('/jobs/{job}/device/{identity}/targets')
    def predicted_targets(owner: UUID, job: UUID, identity: str):
        from .targets import predicted
        return call(lambda: predicted(manager.directory(str(owner),str(job)),identity))

    @api.get('/jobs/{job}/device/{identity}/packet')
    def saved_packet(owner: UUID, job: UUID, identity: str):
        from .device import packet
        return call(lambda: packet(manager.directory(str(owner), str(job)), identity))

    @api.get('/jobs/{job}/device/{identity}/previews/{index}')
    def preview(owner: UUID, job: UUID, identity: str, index: int):
        from .previews import frame
        return call(lambda: frame(manager, manager.directory(str(owner),str(job)),identity,index))

    @api.get('/jobs/{job}/device/{identity}/previews/{index}/pixels')
    def preview_pixels(owner: UUID, job: UUID, identity: str, index: int):
        from .previews import values
        data = call(lambda: values(manager, manager.directory(str(owner),str(job)),identity,index))
        return Response(data, media_type='application/octet-stream', headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})

    @api.post("/jobs")
    def create(owner: UUID, request: Create):
        from .reports import require_measurer
        if request.rubin or request.ztf: call(lambda: require_measurer(manager,str(owner),'starting a run'))
        return call(lambda: manager.create(str(owner), request.dataset, search=request.search.model_dump() if request.search else None, survey=bool(request.survey), execution='browser' if request.survey else request.execution, rubin=bool(request.rubin), ztf=request.ztf))

    @api.get("/jobs/{job}")
    def get(owner: UUID, job: UUID):
        call(lambda: manager.offer_reviews(str(owner), str(job)))
        return call(lambda: manager.get(str(owner), str(job)))

    @api.post("/jobs/{job}")
    def action(owner: UUID, job: UUID, request: Action):
        from .reports import require_measurer
        if request.action in ('load','next'): call(lambda: require_measurer(manager,str(owner)))
        return call(lambda: manager.action(str(owner), str(job), request.action,request.reason,stream=request.stream,discovery=True,visual=True))

    @api.delete("/jobs/{job}")
    def delete(owner: UUID, job: UUID):
        return call(lambda: manager.delete(str(owner), str(job)))

    @api.post("/jobs/{job}/tracks/{track}/review")
    def review(owner: UUID, job: UUID, track: str, request: Review):
        return call(lambda: manager.review(str(owner), str(job), track_id(track), request.decision, observer_code=request.observer_code, reviewer_id=str(request.reviewer_id)))

    @api.post("/jobs/{job}/tracks/{track}/images")
    def images(owner: UUID, job: UUID, track: str):
        return call(lambda: manager.images(str(owner), str(job), track_id(track)))

    @api.post('/jobs/{job}/tracks/{track}/followup')
    def followup(owner: UUID, job: UUID, track: str, request: FollowupAction):
        return call(lambda: manager.followup_action(str(owner), str(job), track_id(track), request.action,stream=request.stream))

    def rendered_frame(owner, job, track, frame, name):
        record = call(lambda: manager.get(str(owner), str(job)))
        track_id(track)
        candidate = next((t for t in (record.get("result") or {}).get("tracks", []) if t["id"] == track), None)
        if not candidate or candidate["images"].get("state") != "ready" or not 0 <= frame < len(candidate["images"]["frames"]):
            raise HTTPException(404, detail="Frame not found")
        path = manager.directory(str(owner), str(job)) / track / name.format(frame)
        if not path.is_file() or path.is_symlink():
            raise HTTPException(404, detail="Frame not found")
        return path

    @api.get("/jobs/{job}/tracks/{track}/frames/{frame}")
    def frame(owner: UUID, job: UUID, track: str, frame: int):
        path = rendered_frame(owner, job, track, frame, "frame-{}.png")
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    @api.get("/jobs/{job}/tracks/{track}/frames/{frame}/pixels")
    def frame_pixels(owner: UUID, job: UUID, track: str, frame: int):
        """Gzipped little-endian uint16 display steps, top row first, as field previews serve them."""
        path = rendered_frame(owner, job, track, frame, "frame-{}.u16.gz")
        return Response(path.read_bytes(), media_type="application/octet-stream", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    @api.get("/jobs/{job}/export")
    def export(owner: UUID, job: UUID):
        record = call(lambda: manager.export(str(owner), str(job)))
        return JSONResponse(record, headers={"Content-Disposition": f'attachment; filename="asteroids-{job}.json"',
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    @api.get('/jobs/{job}/device/{identity}/files/{slot}')
    def device_file(owner: UUID, job: UUID, identity: str, slot: int):
        from .device import asset
        path = call(lambda: asset(manager.directory(str(owner),str(job)),identity,slot))
        return FileResponse(path,media_type='application/gzip',headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})

    @api.get('/jobs/{job}/device/{identity}/known/{row}')
    def device_known(owner: UUID, job: UUID, identity: str, row: int):
        from .device import catalog
        return call(lambda: catalog(manager.directory(str(owner),str(job)),identity,row))

    @api.get('/jobs/{job}/device/{identity}/sources/{slot}')
    def device_source(owner: UUID, job: UUID, identity: str, slot: int):
        from .device import source
        return call(lambda: source(manager,manager.directory(str(owner),str(job)),identity,slot))

    @api.post('/jobs/{job}/device/{identity}/result')
    def device_result(owner: UUID, job: UUID, identity: str, request: DeviceResult):
        from .device import commit, packet
        work=call(lambda:packet(manager.directory(str(owner),str(job)),identity))
        if work['target']['kind']!='followup':raise HTTPException(410,detail='Whole-field results are accepted only from automatic search. Reload and mark an object.')
        with manager.lock:
            call(lambda: commit(manager,manager.directory(str(owner),str(job)),identity,request.model_dump()))
            return manager.get(str(owner),str(job))

    @api.post('/jobs/{job}/device/{identity}/failure')
    def device_failure(owner: UUID, job: UUID, identity: str, request: DeviceFailure):
        from .device import packet
        from ..rubin.storage import atomic_json, now
        path = manager.directory(str(owner),str(job))
        work = call(lambda: packet(path,identity))
        if work['sha256'] != request.packet_sha256: raise HTTPException(422,detail='Source field changed')
        atomic_json(path/'device'/identity/'failure.json',{**request.model_dump(),'execution':'browser','saved_at':now()})
        return {'saved':True}

    return api
