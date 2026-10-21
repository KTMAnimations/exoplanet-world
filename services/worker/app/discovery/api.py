from __future__ import annotations

import io
import json
from typing import Literal
from uuid import UUID
import zipfile

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .archive import ArchiveError, catalog, tic_id
from .manager import DiscoveryManager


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


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["cancel", "save", "pixels"]
    tic: str = "1"
    rank: int = Field(default=1, ge=1, le=3)
    sector: int = Field(default=1, ge=1, le=999)
    disposition: Literal["unreviewed", "follow-up", "known", "rejected"] = "unreviewed"
    notes: str = Field(default="", max_length=4000)

    @field_validator("tic")
    @classmethod
    def target_valid(cls, value):
        return tic_id(value)


def router(manager: DiscoveryManager, authorize):
    api = APIRouter(prefix="/discovery/{owner}", dependencies=[Depends(authorize)])

    def execute(operation):
        try:
            return operation()
        except FileNotFoundError as exc:
            raise HTTPException(404, "Discovery search not found.") from exc
        except ArchiveError as exc:
            raise HTTPException(502, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.get("/catalog")
    def browse(owner: UUID, tic: str = Query(default="", max_length=24), sector: int = Query(default=98, ge=0, le=999),
               source: Literal["auto", "SPOC", "QLP", "TESS-SPOC"] = "QLP", page: int = Query(default=1, ge=1, le=100000)):
        if not tic and not sector:
            raise HTTPException(422, "Choose a sector or enter a TIC ID.")
        return execute(lambda: catalog(tic, sector, source, page))

    @api.get("/jobs")
    def listing(owner: UUID):
        return {"jobs": manager.list(owner)}

    @api.post("/jobs")
    def start(owner: UUID, request: SearchRequest):
        return execute(lambda: manager.create(owner, request.model_dump()))

    @api.get("/jobs/{job_id}")
    def status(owner: UUID, job_id: UUID, summary: bool = False):
        return execute(lambda: manager.status(owner, job_id, detail=not summary))

    @api.post("/jobs/{job_id}")
    def action(owner: UUID, job_id: UUID, request: Action):
        if request.action == "cancel":
            return execute(lambda: manager.cancel(owner, job_id))
        if request.action == "save":
            return execute(lambda: manager.save(owner, job_id, request.tic, request.rank, request.disposition, request.notes))
        return execute(lambda: manager.pixels(owner, job_id, request.tic, request.rank, request.sector))

    @api.delete("/jobs/{job_id}")
    def delete(owner: UUID, job_id: UUID):
        execute(lambda: manager.delete(owner, job_id))
        return {"ok": True}

    @api.get("/jobs/{job_id}/export")
    def export(owner: UUID, job_id: UUID):
        job = execute(lambda: manager.status(owner, job_id))
        if not job.get("results"):
            raise HTTPException(409, "This search has no completed targets to export yet.")
        content = io.BytesIO()
        directory = manager.directory(owner, job_id)
        with zipfile.ZipFile(content, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("search.json", json.dumps(job, indent=2, allow_nan=False))
            for result in job["results"]:
                target = tic_id(result["tic"])
                archive.write(directory / f"curve-{target}.csv", f"TIC-{target}.csv")
            archive.writestr("README.txt", "TESS discovery screening evidence\n\nSearch configuration, source MAST URIs, product SHA-256 hashes, catalog check timestamps, signal metrics, review notes and pixel diagnostics are in search.json.\nCSV time is BTJD (BJD_TDB - 2457000). Raw and corrected fluxes are normalized per sector. QUALITY != 0 cadences and nonfinite/nonpositive corrected fluxes are removed.\nOnly one pipeline/cadence is used per sector. BLS uses five-minute weighted bins; exported cadences retain native timing. Negative dips are retained; high positive outliers are excluded from searching.\nSNR is depth / formal uncertainty assuming independent measurements, not a false-alarm probability. Correlated noise, blends and eclipsing binaries can mimic transits. Screening does not validate or confirm a planet. Review raw curves, repeated sectors, individual transits, pixels, TCE products, nearby stars and literature before proposing a candidate.\nAAVSO submission is for separate ground-based follow-up; these files are not an AAVSO observation report.\n")
        return Response(content.getvalue(), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="tess-search-{job_id}.zip"', "Cache-Control": "private, no-store"})

    return api
