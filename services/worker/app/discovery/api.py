from __future__ import annotations

import io
import json
import tempfile
from typing import Literal
from uuid import UUID
import zipfile

from fastapi import APIRouter, Depends, HTTPException, Path as FastPath, Query
from fastapi.responses import FileResponse, Response, StreamingResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .archive import ArchiveError, catalog, tic_id
from .manager import DiscoveryManager


class EvidenceResponse(StreamingResponse):
    """Close the temporary archive even when an ASGI send disconnects early."""
    def __init__(self, content, *, resource, **kwargs):
        super().__init__(content, **kwargs)
        self.resource = resource

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.resource.close()


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    targets: list[str] = Field(min_length=1, max_length=3)
    sectors: list[int] = Field(min_length=1, max_length=4)
    source: Literal["auto", "SPOC", "QLP", "TESS-SPOC"] = "auto"
    period_min: float = Field(default=.5, ge=.3, le=29, allow_inf_nan=False)
    period_max: float = Field(default=15, ge=.5, le=30, allow_inf_nan=False)
    trend_days: float = Field(default=2, ge=1.5, le=5, allow_inf_nan=False)
    mask_known: bool = False

    @field_validator("targets")
    @classmethod
    def targets_valid(cls, values):
        return list(dict.fromkeys(tic_id(value) for value in values))

    @field_validator("sectors")
    @classmethod
    def sectors_valid(cls, values):
        if any(v < 1 or v > 999 for v in values):
            raise ValueError("Sector must be between 1 and 999.")
        return sorted(set(values))

    @model_validator(mode="after")
    def period_range(self):
        if self.period_min >= self.period_max:
            raise ValueError("Maximum period must exceed minimum period.")
        return self


class SurveyAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["start", "pause", "heartbeat", "leave"]
    client_id: UUID | None = None


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["cancel", "save", "pixels", "render", "source", "details"]
    retry: bool = False
    tic: str = "1"
    rank: int = Field(default=1, ge=1, le=6)
    sector: int = Field(default=1, ge=1, le=999)
    disposition: Literal["unreviewed", "follow-up", "known", "rejected"] = "unreviewed"
    reason: Literal['eclipsing-binary', 'nearby-source', 'systematics', 'stellar-variability', 'other'] | None = None
    notes: str = Field(default="", max_length=4000)

    @field_validator("tic")
    @classmethod
    def target_valid(cls, value):
        return tic_id(value)


class InvestigationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    job_id: UUID
    tic: str = Field(pattern=r'^[0-9]{1,13}$')
    rank: int = Field(ge=1, le=6)


class CatalogInvestigationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=3, max_length=80)
    observation_id: UUID | None = None


class SecondLookRefresh(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['refresh']


class HuntDecision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['keep', 'dismiss', 'reset']
    reason: Literal['systematics', 'variability', 'eclipse', 'other'] | None = None


class SecondLookDecision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['investigate', 'dismiss', 'reset']
    reason: Literal['eclipsing-binary', 'nearby-source', 'systematics', 'stellar-variability', 'other'] | None = None
    notes: str = Field(default='', max_length=2000)


def router(manager: DiscoveryManager, authorize, *, ready=lambda: True):
    def require_ready():
        if not ready():
            raise HTTPException(status_code=503, detail="Discovery is restoring its search index. Retry shortly.",
                                headers={"Retry-After": "5"})
    api = APIRouter(prefix="/discovery/{owner}", dependencies=[Depends(authorize), Depends(require_ready)])

    def execute(operation):
        try:
            return operation()
        except FileNotFoundError as exc:
            raise HTTPException(404, "Discovery search not found.") from exc
        except ArchiveError as exc:
            raise HTTPException(502, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.get('/second-look')
    def second_look_status(owner: UUID):
        from . import second_look
        return execute(lambda: second_look.status(owner))

    @api.post('/second-look')
    def second_look_refresh(owner: UUID, request: SecondLookRefresh):
        from . import second_look
        return execute(second_look.refresh)

    @api.get('/second-look/signals')
    def second_look_signals(owner: UUID, page: int = Query(default=1, ge=1, le=100000), tag: str | None = Query(default=None, max_length=40),
                            hidden: bool = False, review: Literal['open', 'investigated', 'dismissed', 'all'] = 'open',
                            after: UUID | None = None):
        from . import second_look
        return execute(lambda: second_look.page(owner, page, tag, hidden, review, after))

    @api.get('/second-look/signals/{signal_id}')
    def second_look_signal(owner: UUID, signal_id: UUID):
        from . import second_look
        def detail():
            item, raw = second_look.get(owner, signal_id)
            return {**item, 'statistics': {key: raw.get(key) for key in second_look.DETAIL_STATISTICS},
                    'host': second_look.host_signals(item['tic'])}
        return execute(detail)

    @api.get('/second-look/signals/{signal_id}/curve')
    def second_look_curve(owner: UUID, signal_id: UUID):
        from . import review_curve
        return execute(lambda: review_curve.get(owner, signal_id))

    @api.post('/second-look/signals/{signal_id}')
    def second_look_decide(owner: UUID, signal_id: UUID, request: SecondLookDecision):
        from . import second_look
        return execute(lambda: second_look.decide(manager, owner, signal_id, request.action, request.reason, request.notes))

    @api.get('/hunt')
    def hunt_status(owner: UUID):
        from . import hunt
        return execute(lambda: hunt.status(owner))

    @api.get('/hunt/dips')
    def hunt_dips(owner: UUID, campaign: Literal['systems', 'binaries'] = 'systems', review: Literal['open', 'kept', 'dismissed'] = 'open',
                  hidden: bool = False, after: UUID | None = None, page: int = Query(default=1, ge=1, le=100000)):
        from . import hunt
        return execute(lambda: hunt.listing(owner, campaign, review, hidden, after, page))

    @api.get('/hunt/dips/{dip_id}')
    def hunt_dip(owner: UUID, dip_id: UUID):
        from . import hunt
        return execute(lambda: hunt.detail(owner, dip_id))

    @api.post('/hunt/dips/{dip_id}')
    def hunt_decide(owner: UUID, dip_id: UUID, request: HuntDecision):
        from . import hunt
        return execute(lambda: hunt.decide(owner, dip_id, request.action, request.reason))

    @api.get('/toi-followup')
    def toi_followup_list(owner: UUID, view: Literal['lost', 'gaps'] = 'lost', reach: Literal['6in', '40cm', 'all'] = '40cm',
                          page: int = Query(default=1, ge=1, le=1000), unobserved: bool = False):
        from . import toi_followup
        return execute(lambda: toi_followup.listing(view, reach, page, unobserved=unobserved))

    @api.get('/toi-followup/{toi}/periods')
    def toi_followup_periods(owner: UUID, toi: str = FastPath(pattern=r'^[0-9]{1,5}[.][0-9]{2}$')):
        from . import toi_followup
        return execute(lambda: toi_followup.periods(toi))

    @api.get('/investigations')
    def investigations(owner: UUID, page: int = Query(default=1, ge=1, le=100000),
                       group: Literal['ready', 'followup', 'active', 'known'] | None = None,
                       scope: Literal['mine', 'automatic'] | None = None):
        from .investigations import listing
        return execute(lambda: listing(manager, owner, page, group, scope))

    @api.post('/investigations')
    def investigate(owner: UUID, request: InvestigationRequest):
        from .investigations import create
        return execute(lambda: create(manager, owner, request.job_id, request.tic, request.rank))

    @api.get('/candidate-targets')
    def candidate_targets(owner: UUID, name: str = Query(min_length=3, max_length=80)):
        from .catalog_candidates import candidates
        values = execute(lambda: candidates(name))
        return {'candidates': [{key: c[key] for key in ('name', 'tic', 'disposition', 'period_days', 'duration_hours', 'missing')} for c in values]}

    @api.post('/investigations/candidates')
    def investigate_catalog_candidate(owner: UUID, request: CatalogInvestigationRequest):
        from .investigations import create_catalog
        return execute(lambda: create_catalog(manager, owner, request.name, request.observation_id))

    @api.get('/investigations/{investigation_id}')
    def investigation(owner: UUID, investigation_id: UUID):
        from .investigations import public_record, read
        from .survey import enabled
        # The detail view no longer fetches the list just to learn whether processing runs.
        # manager.status takes the supervisor's lock only while it reads each job.
        return execute(lambda: {**public_record(manager, owner, read(owner, investigation_id), detail=True), 'enabled': enabled()})

    @api.post('/investigations/{investigation_id}')
    def retry_investigation(owner: UUID, investigation_id: UUID):
        from .investigations import retry
        return execute(lambda: retry(manager, owner, investigation_id))

    @api.delete('/investigations/{investigation_id}')
    def remove_investigation(owner: UUID, investigation_id: UUID):
        from .investigations import set_removed
        return execute(lambda: set_removed(manager, owner, investigation_id, True))

    @api.delete('/investigations/{investigation_id}/request')
    def withdraw_investigation(owner: UUID, investigation_id: UUID):
        from .investigations import withdraw
        return execute(lambda: withdraw(manager, owner, investigation_id))

    @api.delete('/investigations/{investigation_id}/data')
    def delete_candidate_investigation(owner: UUID, investigation_id: UUID):
        from .investigations import delete_catalog
        return execute(lambda: delete_catalog(manager, owner, investigation_id))

    @api.put('/investigations/{investigation_id}')
    def restore_investigation(owner: UUID, investigation_id: UUID):
        from .investigations import set_removed
        return execute(lambda: set_removed(manager, owner, investigation_id, False))

    @api.get('/survey/signals/{job_id}/{rank}/curve')
    def survey_curve(owner: UUID, job_id: UUID, rank: int = FastPath(ge=1, le=6)):
        from . import review_curve
        return execute(lambda: review_curve.survey(manager, owner, job_id, rank))

    @api.get("/survey")
    def survey_status(owner: UUID, page: int = Query(default=1, ge=1, le=100000), view: Literal["all", "review", "shortlist", "incomplete", "screened", "reported"] = "all"):
        from .survey import status, activity
        with manager.lock:
            state = status(owner, page, view)
            if state.get("active_job"):
                try:
                    state["active_search"] = manager.status(owner, state["active_job"], detail=False)
                except FileNotFoundError:
                    pass
            if state.get('active_search', {}).get('state') not in {'queued', 'running', 'paused'}:
                # Investigations share the worker, but never replace the survey's
                # persistent search cursor or become a newly screened star.
                investigation = next((job for job in manager.list(owner)
                                      if job.get('operation') == 'investigate' and job['state'] in {'queued', 'running', 'paused'}), None)
                if investigation:
                    state.update(active_job=investigation['id'], active_search=investigation)
            state["activity"] = activity(manager, state)
            return state

    @api.post("/survey")
    def survey_control(owner: UUID, request: SurveyAction):
        from .survey import control
        return execute(lambda: control(manager, owner, request.action, request.client_id))

    @api.get("/survey/export")
    def survey_export(owner: UUID):
        from .survey import entries, read
        with manager.lock:
            state = read(owner)
            rows = entries(owner)
        return Response(json.dumps({"survey": state, "entries": rows}), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="survey-audit.json"', "Cache-Control": "private, no-store"})

    @api.get("/jobs/{job_id}/figures/{filename}")
    def figure(owner: UUID, job_id: UUID, filename: str):
        import re
        if not re.fullmatch(r"figure-[0-9]{1,13}-(lightcurve|periodogram|fold-[1-6]|vetting-[1-6]|joint-[1-6]|source-[1-6]|neighbors-[1-6])\.png", filename):
            raise HTTPException(404, "Figure not found.")
        execute(lambda: manager.read(owner, job_id))
        path = manager.directory(owner, job_id) / filename
        if not path.is_file():
            raise HTTPException(404, "Figure not found.")
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    @api.get("/catalog")
    def browse(owner: UUID, tic: str = Query(default="", max_length=24), sector: int = Query(default=98, ge=0, le=999),
               source: Literal["auto", "SPOC", "QLP", "TESS-SPOC"] = "QLP", page: int = Query(default=1, ge=1, le=100000)):
        if not tic and not sector:
            raise HTTPException(422, "Choose a sector or enter a TIC ID.")
        return execute(lambda: catalog(tic, sector, source, page))

    @api.get("/jobs")
    def listing(owner: UUID):
        return {"jobs": manager.list(owner, limit=50)}

    @api.post("/jobs")
    def start(owner: UUID, request: SearchRequest):
        return execute(lambda: manager.create(owner, request.model_dump()))

    @api.get("/jobs/{job_id}")
    def status(owner: UUID, job_id: UUID, summary: bool = False):
        def read():
            job = manager.status(owner, job_id, detail=not summary)
            from .hunt import catalogued_binary
            # The page compares each signal's period with the star's catalogued binary.
            for result in job.get('results', []) if not summary else []:
                result['binary_catalog'] = catalogued_binary(result.get('tic'))
            return job
        return execute(read)

    @api.post("/jobs/{job_id}")
    def action(owner: UUID, job_id: UUID, request: Action):
        def apply():
            from .retention import DetailsPending
            try:
                if request.action == 'details':
                    return manager.request_details(owner, job_id, request.retry)
                if request.action == 'render':
                    return manager.request_render(owner, job_id)
                if request.action == 'source':
                    return manager.enqueue_stage(owner, job_id, 'source')
                if request.action == 'cancel':
                    return manager.cancel(owner, job_id)
                if request.action == 'save':
                    return manager.save(owner, job_id, request.tic, request.rank, request.disposition, request.notes, request.reason)
                return manager.pixels(owner, job_id, request.tic, request.rank, request.sector)
            except DetailsPending:
                return manager.status(owner, job_id)
        return execute(apply)

    @api.delete("/jobs/{job_id}")
    def delete(owner: UUID, job_id: UUID):
        execute(lambda: manager.delete(owner, job_id))
        return {"ok": True}

    @api.get("/jobs/{job_id}/export")
    def export(owner: UUID, job_id: UUID, summary: bool = False):
        job = execute(lambda: manager.status(owner, job_id))
        if summary:
            from .retention import compact_result
            return Response(json.dumps({'schema':1,'kind':'screening-record','job':compact_result(job)}, allow_nan=False),
                media_type='application/json', headers={'Content-Disposition':f'attachment; filename="discovery-{job_id}-screening.json"',
                                                       'Cache-Control':'private, no-store'})
        if job.get('evidence', {}).get('state', 'ready') != 'ready':
            raise HTTPException(409, 'Open this result to rebuild its detailed data before exporting.')
        if not job.get("results"):
            raise HTTPException(409, "This search has no completed targets to export yet.")
        content = tempfile.TemporaryFile(mode="w+b")
        directory = manager.directory(owner, job_id)
        try:
            with zipfile.ZipFile(content, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("search.json", json.dumps(job, indent=2, allow_nan=False))
                for result in job["results"]:
                    target = tic_id(result["tic"])
                    if not any((directory / f'curve-{target}{suffix}').is_file() for suffix in ('.npz', '.csv')):
                        continue  # An incomplete catalog report can still be exported.
                    from .cadence import write_csv
                    with archive.open(f'TIC-{target}.csv', 'w', force_zip64=True) as payload:
                        with io.TextIOWrapper(payload, encoding='utf-8', newline='') as text:
                            write_csv(directory / f'curve-{target}.npz', text)
                for evidence in directory.glob('heldout-*.npz'):
                    with archive.open(evidence.with_suffix('.csv').name, 'w', force_zip64=True) as payload:
                        with io.TextIOWrapper(payload, encoding='utf-8', newline='') as text:
                            write_csv(evidence, text)
                included = set()
                for pattern in ("catalog-candidate.json", "curve-*.npz", "heldout-*.npz", "*.meta.json", "prediction-*.json", "original-result.json", '*source-reference.json', 'pixels-*.json', 'pixels-*.fits', 'source-*.json', 'gaia-*.csv', 'validation-*'):
                    for evidence in directory.glob(pattern):
                        if evidence.name not in included:
                            archive.write(evidence, evidence.name)
                            included.add(evidence.name)
                for evidence in directory.glob('heldout-*.csv'):
                    if not evidence.with_suffix('.npz').exists():
                        archive.write(evidence, evidence.name)
                for name in ('investigation.json', 'source-check.json', 'archive-checks.json', 'validation-input.json', 'report.txt'):
                    if (directory / name).is_file() and name not in included:
                        archive.write(directory / name, name)
                        included.add(name)
                for evidence in (directory / 'pixel-evidence').rglob('*'):
                    if evidence.is_file() and evidence.suffix in {'.json', '.fits', '.gz', '.bsp'}:
                        archive.write(evidence, str(evidence.relative_to(directory)))
                for evidence in (directory / 'archive-evidence').rglob('*'):
                    if evidence.is_file() and evidence.suffix in {'.gz', '.json', '.ecsv'}:
                        archive.write(evidence, str(evidence.relative_to(directory)))
                if job.get('investigation_id'):
                    contribution = manager.reviews(owner, job_id).parent.parent / 'investigation-contributions' / f"{job['investigation_id']}.json"
                    if contribution.is_file():
                        archive.write(contribution, 'your-contribution.json')
                if (directory / 'investigation.json').is_file():
                    archive.writestr('replot_investigation_source.py', "from pathlib import Path\nimport sys, os\nos.environ['EXOPLANET_WORLD_WORK_ROOT'] = os.environ['EXORELAY_WORK_ROOT'] = str(Path('.reproduction').resolve())\nsys.path.insert(0, str(Path('investigation-source').resolve()))\nfrom app.discovery.investigation_science import replot_source\nreplot_source(Path('.'))\n")
                for figure in directory.glob("figure-*.png"):
                    archive.write(figure, figure.name)
                for folder in ("source", "followup-source", "recheck-source", "search-source", "render-source", "attribution-source", "investigation-source"):
                    from .evidence import bundle_files
                    for source, name in execute(lambda: bundle_files(directory, folder)):
                        archive.write(source, name)
                from .evidence import catalog_files
                for source, name in execute(lambda: catalog_files(job['results'])):
                    archive.write(source, name)
                archive.writestr('catalogs/README.txt', 'Normalized JSON snapshots are addressed by the SHA-256 of their canonical sorted compact JSON. Publisher bytes, where retained, are addressed by their raw SHA-256. search.json records catalog URLs, versions, coverage and freshness; a stale or unavailable lookup cannot establish novelty. Catalog evidence is shared in storage and expanded into this portable export.\n')
                archive.writestr("replot.py", "from pathlib import Path\nimport json, shutil, sys, os\nos.environ['EXOPLANET_WORLD_WORK_ROOT'] = os.environ['EXORELAY_WORK_ROOT'] = str(Path('.reproduction').resolve())\nsys.path.insert(0, str(Path('source').resolve()))\nfor result in json.loads(Path('search.json').read_text())['results']:\n    tic = result['tic']\n    if not Path(f'TIC-{tic}.csv').exists():\n        continue\n    from app.discovery.reports import build_reports\n    shutil.copyfile(f'TIC-{tic}.csv', f'curve-{tic}.csv')\n    build_reports(Path('.'), result)\n")
                archive.writestr("replot_combined.py", "from pathlib import Path\nimport json, shutil, sys, os\nos.environ['EXOPLANET_WORLD_WORK_ROOT'] = os.environ['EXORELAY_WORK_ROOT'] = str(Path('.reproduction').resolve())\nsource = 'followup-source' if Path('followup-source').exists() else 'source'\nsys.path.insert(0, str(Path(source).resolve()))\nfrom app.discovery.joint import add_joint_report\nfor result in json.loads(Path('search.json').read_text())['results']:\n    tic = result['tic']\n    shutil.copyfile(f'TIC-{tic}.csv', f'curve-{tic}.csv')\n    add_joint_report(Path('.'), result)\n    Path(f'joint-recomputed-{tic}.json').write_text(json.dumps(result.get('followup', {}).get('joint'), indent=2))\n")
                archive.writestr('replot_source.py', "from pathlib import Path\nimport hashlib, json, sys, os\nos.environ['EXOPLANET_WORLD_WORK_ROOT'] = os.environ['EXORELAY_WORK_ROOT'] = str(Path('.reproduction').resolve())\nsource = 'attribution-source' if Path('attribution-source').exists() else 'source'\nsys.path.insert(0, str(Path(source).resolve()))\nfrom app.discovery.pixels import pixel_review\nfor result in json.loads(Path('search.json').read_text())['results']:\n    neighbors = result.get('source_checks', {}).get('gaia', {}).get('rows', [])\n    for candidate in result['candidates']:\n        for check in candidate.get('source_attribution', {}).get('sectors', []):\n            if not check.get('pixel_sha256'):\n                continue\n            sector = check['sector']\n            path = Path(f\"pixels-{result['tic']}-{sector}.fits\")\n            if hashlib.sha256(path.read_bytes()).hexdigest() != check['pixel_sha256']:\n                raise ValueError('Retained pixel hash mismatch')\n            output = pixel_review(result, candidate['rank'], sector, directory=Path('.'), neighbors=neighbors)\n            Path(f\"source-recomputed-{result['tic']}-{candidate['rank']}-{sector}.json\").write_text(json.dumps(output, indent=2, allow_nan=False))\n")
                archive.writestr("README.txt", "TESS discovery screening evidence\n\nCatalog candidate investigations measure the selected TOI at its published ephemeris; they are not independent detections. catalog-candidate.json retains the exact NASA row and timing uncertainties. The first report uses at most the latest two available sectors, listed with all unexamined sectors in search.json. An incomplete report may have no photometry to replot.\n\nScientific figures are generated by Lightkurve and LEO-Vetter. Exact wrapper source and hashes are included for searches with reports. Install the software versions in search.json and run python replot.py to regenerate figures and flux tests offline from the exported cadences. Legacy searches may not include reports/source. Follow-up jobs keep the original search plots and source; their new measurements use the versions in result.followup.software and code in followup-source/app/discovery, with retained inputs in heldout-*.csv and recorded predictions in prediction-*.json. Combined fits can be regenerated offline with python replot_combined.py using the recorded follow-up software versions. The original predictions and combined fit are separate. Combined-fit inputs, detrending masks, search windows, conditional covariance and competing aliases are recorded in result.followup.joint. The periodogram display retains peaks in 1600 buckets. LEO thresholds are defaults, not calibrated planet probabilities. Automatic source evidence and conditional physical fits, when present, are included. Investigation reports, retained difference-image inputs, definitive timing kernels and account-only contribution records are included when present; python replot_investigation_source.py replays those retained source figures separately from automatic source diagnostics. External calibration, unresolved companions and planet validation require scientific review.\n\nSearch configuration, source MAST URIs, product SHA-256 hashes, catalog check timestamps, signal metrics, review notes and pixel diagnostics are in search.json.\nLossless NPZ cadence files include schema/version and SHA-256 sidecars. CSV files are export views at native precision. Source bundles are expanded here for portable reproduction.\nCSV time is BTJD (BJD_TDB - 2457000). Raw and corrected fluxes are normalized per sector. QUALITY != 0 cadences and nonfinite/nonpositive corrected fluxes are removed.\nOnly one pipeline/cadence is used per sector. BLS uses five-minute weighted bins; exported cadences retain native timing. Negative dips are retained; high positive outliers are excluded from searching.\nSNR is depth / formal uncertainty assuming independent measurements, not a false-alarm probability. Correlated noise, blends and eclipsing binaries can mimic transits. Screening does not validate or confirm a planet. Review raw curves, repeated sectors, individual transits, pixels, TCE products, nearby stars and literature before proposing a candidate.\nAAVSO submission is for separate ground-based follow-up; these files are not an AAVSO observation report.\n")
            length = content.tell()
            content.seek(0)
            def chunks():
                try:
                    while piece := content.read(1024 * 1024):
                        yield piece
                finally:
                    content.close()
            return EvidenceResponse(chunks(), resource=content, media_type='application/zip', background=BackgroundTask(content.close),
                headers={'Content-Disposition': f'attachment; filename="tess-search-{job_id}.zip"',
                         'Content-Length': str(length), 'Cache-Control': 'private, no-store'})
        except BaseException:
            content.close()
            raise

    from .remote_api import router as remote_router
    api.include_router(remote_router(manager))
    return api
