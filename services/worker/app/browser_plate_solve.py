"""explicit reference frame solves for browser observations"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
from threading import Event
import time
from typing import Literal
from uuid import UUID

import numpy as np
from astropy.io import fits
from pydantic import BaseModel, ConfigDict, Field

from . import astap, local_astrometry
from .astrometry import ACTIVE, HEADER_WCS_KEYS, plate_solver
from .catalog_targets import resolve_planet_coordinates
from .image_analysis import image_too_large
from .models import PlanetName

MAX_IMAGE_BYTES = 68 * 1024**2
SOI_MATCH_REVISION = 3


class BrowserSolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attempt: UUID
    reference_file: str = Field(min_length=1, max_length=260)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    planet_name: PlanetName
    calibrated: bool = False
    solver: Literal["auto", "astap", "local-astrometry.net"] = "auto"
    request_id: UUID | None = None
    force: bool = False
    hints: dict[str, float] = Field(default_factory=dict, max_length=16)


def capabilities():
    astap_ready = astap.configuration() is not None
    astrometry_ready = local_astrometry.configuration() is not None
    return {"configured": astap_ready or astrometry_ready,
            "astap_configured": astap_ready, "local_astrometry_configured": astrometry_ready,
            "nova_configured": False, "execution_location": "server"}


def solve_path(job_id: UUID, request: BrowserSolveRequest) -> Path:
    #makes active solves visible to idle check
    root = Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", "/work")) / f"browser-solve-{job_id}"
    identity = [str(request.attempt), request.reference_file, request.revision,
                request.planet_name, request.calibrated]
    digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return root / f"plate-solve-{digest}.json"


def _base(request):
    return {"reference_file": request.reference_file, "frame_review_revision": request.revision,
            "planet_name": request.planet_name, "calibrated": request.calibrated,
            "catalog_host": request.planet_name.rsplit(" ", 1)[0], "markers": []}


def status(job_id: UUID, request: BrowserSolveRequest) -> dict:
    path = solve_path(job_id, request)
    with plate_solver.lock:
        payload = json.loads(path.read_text()) if path.is_file() else {
            **_base(request), "state": "idle", "message": "Ready to plate solve one reference frame on the server."}
        if payload["state"] in ACTIVE and path not in plate_solver.tasks:
            payload.update(state="failed", message="The server plate solve was interrupted. Try again.")
            plate_solver._write(path, payload)
    #retry failures from older detector matching
    if (payload["state"] == "failed" and payload.get("requested_solver") == "auto"
            and payload.get("soi_attempted", 0) in range(SOI_MATCH_REVISION)
            and _soi_context(path, request, payload.get("width"), payload.get("height")) is not None):
        payload["superseded"] = True
    return {**payload, **capabilities()}


def cancel(job_id: UUID, request: BrowserSolveRequest) -> dict:
    path = solve_path(job_id, request)
    with plate_solver.lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.loads(path.read_text()) if path.is_file() else {**_base(request), "state": "idle"}
        if request.request_id:
            #remember stop even if upload is later
            cancelled = payload.get("cancelled_requests", [])
            payload["cancelled_requests"] = list(dict.fromkeys([*cancelled, str(request.request_id)]))[-64:]
            if payload.get("request_id") and payload["request_id"] != str(request.request_id):
                plate_solver._write(path, payload)
                return {**payload, **capabilities()}
        if event := plate_solver.tasks.get(path):
            event.set()
        #completed wcs survives stale cancel
        if payload.get("state") != "succeeded":
            payload.update(state="cancelled", message="Server plate solve stopped. Manual selection remains available.")
        plate_solver._write(path, payload)
    return {**payload, **capabilities()}


def _image(content: bytes, *, reference_file=None) -> tuple[bytes, int, int]:
    if not content or len(content) > MAX_IMAGE_BYTES:
        raise ValueError("Choose a reference frame up to 16 megapixels for server plate solving.")
    try:
        #check dimensions before allocating conversion
        with fits.open(io.BytesIO(content), memmap=False, do_not_scale_image_data=True) as hdul:
            header = hdul[0].header
            width, height = header.get("NAXIS1", 0), header.get("NAXIS2", 0)
            if (len(hdul) != 1 or header.get("NAXIS") != 2 or not isinstance(width, int)
                    or not isinstance(height, int) or min(width, height) < 8
                    or image_too_large(width, height, reference_file=reference_file) or header.get("BITPIX") != -32
                    or "BSCALE" in header or "BZERO" in header):
                raise ValueError
            pixels = np.asarray(hdul[0].data, dtype=np.float32)
            if pixels.shape != (height, width) or not np.isfinite(pixels).any():
                raise ValueError
            buffer = io.BytesIO()
            fits.PrimaryHDU(data=pixels).writeto(buffer)
            return buffer.getvalue(), width, height
    except (OSError, ValueError, TypeError, IndexError, OverflowError):
        raise ValueError("The browser reference image is invalid. Reopen it and try again.") from None


def start(job_id: UUID, request: BrowserSolveRequest, content: bytes) -> dict:
    ready = capabilities()
    if not ready["configured"] or request.solver == "astap" and not ready["astap_configured"] or request.solver == "local-astrometry.net" and not ready["local_astrometry_configured"]:
        raise ValueError("The selected installed plate solver is unavailable on the server. Manual selection remains available.")
    content, width, height = _image(content, reference_file=request.reference_file)
    allowed = {"center_ra", "center_dec", "radius", "scale_lower", "scale_upper", "scale_est", "scale_err", *HEADER_WCS_KEYS}
    if set(request.hints) - allowed or not all(np.isfinite(value) for value in request.hints.values()):
        raise ValueError("Invalid plate-solving hints.")
    path = solve_path(job_id, request)
    event = Event()
    with plate_solver.lock:
        previous = json.loads(path.read_text()) if path.is_file() else {}
        cancelled = previous.get("cancelled_requests", [])
        if request.request_id and str(request.request_id) in cancelled:
            return {**_base(request), **ready, "state": "cancelled", "message": "Plate solving stopped."}
        if path in plate_solver.tasks:
            return {**json.loads(path.read_text()), **ready}
        if len(plate_solver.tasks) >= 4:
            raise ValueError("The server plate solver is busy. Try again shortly.")
        if not request.force and path.is_file():
            previous = json.loads(path.read_text())
            if previous.get("state") == "succeeded":
                return {**previous, **ready}
        path.parent.mkdir(parents=True, exist_ok=True)
        #supersede older reference solves
        for old_path, old_event in list(plate_solver.tasks.items()):
            if old_path.parent == path.parent:
                old_event.set()
        for old_path in path.parent.glob("plate-solve-*.json"):
            if old_path != path and old_path not in plate_solver.tasks:
                old_path.unlink(missing_ok=True)
        engine = "astap" if ready["astap_configured"] and request.solver != "local-astrometry.net" and (request.solver == "astap" or height >= astap.MIN_AUTO_HEIGHT or not ready["local_astrometry_configured"]) else "local-astrometry.net"
        payload = {**_base(request), "state": "queued", "solver": engine,
                   "request_id": str(request.request_id) if request.request_id else None,
                   "cancelled_requests": cancelled,
                   "requested_solver": request.solver, "width": width, "height": height,
                   "geometry_preserved": True, "started_at": time.time(),
                   "message": "Plate solving the reference frame on the server…"}
        plate_solver._write(path, payload)
        plate_solver.tasks[path] = event
        try:
            plate_solver.executor.submit(_run, path, payload, content, request, event)
        except RuntimeError:
            plate_solver.tasks.pop(path, None)
            payload.update(state="failed", message="The server plate solver is restarting. Try again.")
            plate_solver._write(path, payload)
            raise ValueError(payload["message"]) from None
    return {**payload, **ready}


def _confirmed_archive_pointing(request: BrowserSolveRequest) -> bool:
    """Compare original image pointing with the saved host catalog."""
    if request.solver != "auto" or not request.reference_file.startswith("science/noirlab-"):
        return False
    from .noirlab import NAME, HOST_RADIUS
    if not NAME.fullmatch(request.reference_file.removeprefix("science/")):
        return False
    from .archive_host_positions import position, separation
    from .lco_host_catalog import host_key
    hints = request.hints
    ra, dec = hints.get("center_ra"), hints.get("center_dec")
    if (ra is None or dec is None or not 0 <= ra < 360 or not -90 <= dec <= 90
            or not 1 <= hints.get("radius", 2.) <= 3):
        return False
    target = position(host_key(request.planet_name))
    return target is not None and separation((ra, dec), target) <= HOST_RADIUS


def _soi_context(path, request, width, height):
    if request.solver != "auto" or (width, height) != (2048, 2028):
        return None
    from .noirlab import MANIFEST, NAME, check_manifest
    from .noirlab_metadata import PROFILES, SOI_LAYOUTS
    name = request.reference_file.removeprefix("science/")
    if not request.reference_file.startswith("science/") or not NAME.fullmatch(name):
        return None
    try:
        job = UUID(path.parent.name.removeprefix("browser-solve-"))
        source = path.parent.parent / str(job) / MANIFEST
        if source.is_symlink() or source.parent.is_symlink() or not source.is_file() or source.stat().st_size > 16 * 1024**2:
            return None
        manifest = json.loads(source.read_text())
        if manifest["layout"] not in SOI_LAYOUTS:
            return None
        for frame in check_manifest(manifest):
            if frame["role"] == "science" and frame["filename"] == name:
                return fits.Header({"NLLAYOUT": manifest["layout"], "DATE-OBS": frame["observed_at"],
                                    "PIXSCALE": PROFILES["soar", "soi"]["pixel_scale"] * 2})
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def _run(path, payload, content, request, event):
    catalog_unavailable = False

    def update(**changes):
        with plate_solver.lock:
            if event.is_set():
                raise InterruptedError
            #stop for other upload survives log updates
            latest = json.loads(path.read_text()) if path.is_file() else {}
            payload["cancelled_requests"] = latest.get("cancelled_requests", [])
            payload.update(changes, last_checked_at=time.time())
            plate_solver._write(path, payload)

    try:
        update(state="solving")
        hints = dict(request.hints)
        if "center_ra" not in hints or "center_dec" not in hints:
            try:
                target = resolve_planet_coordinates(request.planet_name, timeout_seconds=8)
            except (OSError, ValueError):
                target = None
            if target:
                hints.update(center_ra=target["ra"], center_dec=target["dec"], radius=hints.get("radius", 2.))
        def progress(log):
            update(solver_log=log)
        context = _soi_context(path, request, payload["width"], payload["height"])
        if context is not None:
            from .comparison_stars import GaiaUnavailable
            from .guided_astrometry import solve
            update(soi_attempted=SOI_MATCH_REVISION)
            try:
                with fits.open(io.BytesIO(content), memmap=False) as image:
                    solution, metrics = solve(image[0].data, context, request.planet_name, event,
                                              hints=hints, progress=progress)
            except InterruptedError:
                raise
            except GaiaUnavailable:
                catalog_unavailable = True
            except (OSError, ValueError, RuntimeError, np.linalg.LinAlgError):
                pass
            else:
                header = solution.tostring()
                update(state="succeeded", solver="gaia-pattern", wcs_header=header, **metrics,
                       wcs_sha256=hashlib.sha256(header.encode()).hexdigest(),
                       message="Plate solved on the server. Applying the WCS in your browser.")
                return
        if payload["solver"] == "astap":
            try:
                result = astap.solve(content, path.parent, payload["width"], payload["height"], hints,
                                     event, progress, timeout_seconds=30 if request.solver == "auto" else 120)
            except astap.AstapError:
                if request.solver != "auto" or local_astrometry.configuration() is None:
                    raise
                update(solver="local-astrometry.net", message="Matching the reference frame with Astrometry.net on the server…")
                result = None
        else:
            result = None
        if result is None:
            result = local_astrometry.solve(content, path.parent, payload["width"], payload["height"],
                                            hints, event, progress, timeout_seconds=300,
                                            allow_blind=not _confirmed_archive_pointing(request))
        #keep only the validated transform
        with fits.open(io.BytesIO(result), memmap=False) as hdul:
            header = hdul[0].header.tostring()
        update(state="succeeded", wcs_header=header,
               wcs_sha256=hashlib.sha256(header.encode()).hexdigest(),
               message="Plate solved on the server. Applying the WCS in your browser.")
    except InterruptedError:
        pass
    except (astap.AstapError, local_astrometry.LocalAstrometryError) as exc:
        if not event.is_set():
            #keep catalog outages eligible for retry
            update(state="failed", message="Gaia catalog lookup is unavailable. Try again shortly."
                   if catalog_unavailable else str(exc))
    except Exception:
        if not event.is_set():
            update(state="failed", message="The server plate solve failed. Try another reference frame or select the target manually.")
    finally:
        with plate_solver.lock:
            if plate_solver.tasks.get(path) is event:
                if event.is_set() and path.is_file():
                    latest = json.loads(path.read_text())
                    if latest.get("state") in ACTIVE:
                        plate_solver._write(path, {**latest, "state": "cancelled", "message": "Server plate solve stopped."})
                plate_solver.tasks.pop(path, None)
