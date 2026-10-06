"""Private, asynchronous Nova plate solving; WCS only aids star selection."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock
from uuid import uuid4

import astropy.units as u
import numpy as np
import requests
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.wcs import WCS
from astropy.wcs.utils import proj_plane_pixel_scales

from .calibration import calibrate_reference
from .color_camera import read_identification_image
from .reference_context import reference_context
from . import astap

NOVA = "https://nova.astrometry.net"
ACTIVE = {"queued", "uploading", "solving"}


class PlateSolveError(ValueError):
    """Only operator-written, credential-free messages may reach the user."""


def project_chart(wcs: WCS, chart: dict, width: int, height: int) -> list[dict]:
    """Catalog positions -> zero-based FITS pixels, NOT top-left PNG pixels."""
    markers = []
    entries = [{"ra": chart.get("ra"), "dec": chart.get("dec"), "label": "Target", "kind": "catalog-target"}]
    entries += [{**star, "kind": "catalog-comparison"} for star in chart.get("photometry", [])]
    for entry in entries:
        try:
            ra_unit = u.hourangle if isinstance(entry["ra"], str) and ":" in entry["ra"] else u.deg
            coordinate = SkyCoord(entry["ra"], entry["dec"], unit=(ra_unit, u.deg), frame="icrs")
            x, y = wcs.celestial.world_to_pixel(coordinate)
            if np.isfinite([x, y]).all() and 0 <= x < width and 0 <= y < height:
                markers.append({"pixel": [float(x), float(y)], "label": str(entry["label"])[:32],
                                "kind": entry["kind"], "ra": float(coordinate.ra.deg), "dec": float(coordinate.dec.deg)})
        except (ValueError, TypeError, KeyError):
            continue
    return markers


def chart_projection_message(chart: dict, markers: list) -> str:
    if markers:
        return "Plate solved. Check the catalog markers against the visible stars."
    if chart.get("ra") is not None and chart.get("dec") is not None:
        return "Plate solved, but no catalog markers fall inside this image. Check the selected planet and reference frame."
    return "Plate solved; catalog lookup is unavailable. Match stars manually or reload to retry the lookup."


def solve_hints(header: fits.Header, width: int, height: int) -> dict:
    """Use approximate metadata to constrain a fresh solve, never accept it as solved."""
    hints = {}
    radius = 2.0
    if header.get("CTYPE1") and header.get("CTYPE2"):
        try:
            wcs = WCS(header).celestial
            if wcs.has_celestial:
                scales = np.asarray(proj_plane_pixel_scales(wcs), dtype=float) * 3600
                if np.isfinite(scales).all() and (scales > 0).all() and (scales < 1000).all():
                    hints.update(scale_units="arcsecperpix", scale_type="ul",
                                 scale_lower=float(scales.min() * .75), scale_upper=float(scales.max() * 1.25))
                center = wcs.pixel_to_world((width - 1) / 2, (height - 1) / 2).icrs
                corners = wcs.pixel_to_world([0, width - 1, 0, width - 1], [0, 0, height - 1, height - 1]).icrs
                extent = float(center.separation(corners).deg.max())
                if np.isfinite([center.ra.deg, center.dec.deg, extent]).all():
                    radius = min(180., max(2., extent + 1.))
                    hints.update(center_ra=float(center.ra.deg), center_dec=float(center.dec.deg), radius=radius)
        except (ValueError, TypeError, AttributeError):
            pass
    if "scale_units" not in hints:
        for key in ("IM_SCALE", "PIXSCALE", "SECPIX"):
            try:
                scale = float(header.get(key, 0))
                if np.isfinite(scale) and 0 < scale < 1000:
                    hints.update(scale_units="arcsecperpix", scale_type="ev", scale_est=scale, scale_err=25)
                    break
            except (ValueError, TypeError):
                continue
    if "center_ra" not in hints:
        for ra_key, dec_key in (("OBJCTRA", "OBJCTDEC"), ("RA", "DEC")):
            try:
                ra, dec = header[ra_key], header[dec_key]
                # Sexagesimal RA is in hours; numeric RA is in degrees.
                unit = u.hourangle if isinstance(ra, str) and re.search(r"[:h\s]", ra.strip()) else u.deg
                center = SkyCoord(ra, dec, unit=(unit, u.deg), frame="icrs")
                if np.isfinite([center.ra.deg, center.dec.deg]).all():
                    hints.update(center_ra=float(center.ra.deg), center_dec=float(center.dec.deg), radius=radius)
                    break
            except (KeyError, ValueError, TypeError):
                continue
    scale_max = hints.get("scale_upper", hints.get("scale_est", 0) * 1.25)
    if scale_max:
        # Include the full field plus pointing tolerance, even when it is wide.
        radius = min(180., max(radius, np.hypot(width, height) * scale_max / 7200 + 1.))
        if "center_ra" in hints:
            hints["radius"] = float(radius)
    return hints


def _response(response: requests.Response) -> dict:
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or payload.get("status") == "error":
        # Nova's raw errors can contain credentials. Never expose them.
        raise PlateSolveError("Astrometry.net rejected the request. Check the API key or try again.")
    return payload


def solver_log(client, job: int, secrets: tuple[str, ...]) -> str | None:
    """Logs are optional: a missing log must never interrupt a solve."""
    try:
        with client.get(f"{NOVA}/joblog/{job}", timeout=(5, 8), stream=True) as response:
            response.raise_for_status()
            if "text/plain" not in response.headers.get("Content-Type", ""):
                return None
            content = bytearray()
            for chunk in response.iter_content(8192):
                content.extend(chunk)
                # Keep the end of the stream: terminal diagnostics follow progress.
                if len(content) > 262144:
                    del content[:-262144]
            text = bytes(content).decode("utf-8", errors="replace")
            for secret in secrets:
                if secret:
                    text = text.replace(secret, "[redacted]")
            text = re.sub(r"(?im)^.*(?:apikey|api_key|session|authorization|cookie).*$", "[redacted]", text)
            text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
            return "\n".join(text.splitlines()[-120:])[-16000:]
    except (requests.RequestException, ValueError):
        return None


def detected_sources_preview(client, job: int, submission: int) -> str | None:
    """Source extraction does not require a successful WCS; preview is optional."""
    try:
        with client.get(f"{NOVA}/extraction_image_display/{job}",
                        headers={"Referer": f"{NOVA}/status/{submission}"},
                        timeout=(5, 8), stream=True) as response:
            response.raise_for_status()
            if response.headers.get("Content-Type", "").split(";")[0].strip() != "image/png":
                return None
            content = bytearray()
            for chunk in response.iter_content(8192):
                content.extend(chunk)
                if len(content) > 4 * 1024 * 1024:
                    return None
            if not content.startswith(b"\x89PNG\r\n\x1a\n"):
                return None
            return "data:image/png;base64," + base64.b64encode(content).decode("ascii")
    except (requests.RequestException, ValueError):
        return None


class PlateSolver:
    def __init__(self):
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="plate-solve")
        self.lock = Lock()
        self.tasks: dict[Path, Event] = {}

    @staticmethod
    def _path(dataset: Path, reference: dict | None = None) -> Path:
        review = reference or reference_context(dataset)
        identity = json.dumps([review["reference_file"], review["revision"]]).encode()
        return dataset.parent / f"plate-solve-{hashlib.sha256(identity).hexdigest()}.json"

    @staticmethod
    def capabilities() -> dict:
        nova = bool(os.environ.get("ASTROMETRY_API_KEY"))
        local = astap.configuration() is not None
        return {"configured": nova or local, "nova_configured": nova, "astap_configured": local}

    def status(self, dataset: Path, reference: dict | None = None, *, planet_name: str) -> dict:
        planet_name = planet_name.strip()
        review = reference or reference_context(dataset)
        path = self._path(dataset, review)
        # Preserve the existing single-frame cache when upgrading older observations.
        legacy = dataset.parent / "plate-solve.json"
        if not path.exists() and legacy.exists():
            previous = json.loads(legacy.read_text())
            if (previous.get("reference_file") == review["reference_file"]
                    and previous.get("frame_review_revision") == review["revision"]):
                self._write(path, previous)
                old_wcs = dataset.parent / "reference-wcs.fits"
                if previous.get("state") == "succeeded" and old_wcs.exists():
                    path.with_suffix(".fits").write_bytes(old_wcs.read_bytes())
        payload = json.loads(path.read_text()) if path.exists() else {"state": "idle", "message": ""}
        if (payload.get("frame_review_revision") != review["revision"]
                or payload.get("reference_file") != review["reference_file"]
                or payload.get("planet_name") != planet_name):
            payload = {"state": "idle", "message": ""}
        with self.lock:
            if payload["state"] in ACTIVE and path not in self.tasks:
                payload.update(state="failed", message="Plate solving was interrupted. Try again.")
        if payload["state"] == "succeeded" and payload.get("chart_projection_version", 0) < 2 and path.with_suffix(".fits").exists():
            from .preview import reference_chart
            chart = reference_chart(dataset, planet_name.rsplit(" ", 1)[0].strip(), planet_name=planet_name)
            if chart:
                try:
                    with fits.open(path.with_suffix(".fits")) as hdul:
                        wcs = WCS(hdul[0].header)
                        markers = project_chart(wcs, chart, payload["width"], payload["height"])
                    refreshed = {**payload, "markers": markers, "message": chart_projection_message(chart, markers), "chart_projection_version": 2}
                    with self.lock:
                        if path.exists() and json.loads(path.read_text()) == payload:
                            self._write(path, refreshed)
                            payload = refreshed
                except (OSError, ValueError, KeyError):
                    pass
        return {**payload, **self.capabilities(),
                "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
                "planet_name": planet_name, "catalog_host": planet_name.rsplit(" ", 1)[0].strip()}

    def cancel(self, dataset: Path, reference: dict | None = None, *, planet_name: str) -> dict:
        planet_name = planet_name.strip()
        review = reference or reference_context(dataset)
        path = self._path(dataset, review)
        # A stale browser must not cancel the solve of a different reference.
        current = self.status(dataset, review, planet_name=planet_name)
        if current["state"] not in ACTIVE:
            return current
        with self.lock:
            latest = json.loads(path.read_text()) if path.exists() else {}
            if (latest.get("reference_file") != review["reference_file"]
                    or latest.get("frame_review_revision") != review["revision"]
                    or latest.get("planet_name") != planet_name):
                return {"state": "idle", "message": "", **self.capabilities(),
                        "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
                        "planet_name": planet_name, "catalog_host": planet_name.rsplit(" ", 1)[0].strip()}
            if event := self.tasks.get(path):
                event.set()
            if latest.get("state") in ACTIVE:
                latest.update(state="cancelled", message="Plate solving stopped. You can still select stars manually.")
                self._write(path, latest)
        return self.status(dataset, review, planet_name=planet_name)

    def cancel_all(self, dataset: Path) -> None:
        """Upload removal/cancellation must also work with an unreadable reference."""
        with self.lock:
            paths = set(dataset.parent.glob("plate-solve-*.json")) | {dataset.parent / "plate-solve.json"}
            paths.update(path for path in self.tasks if path.parent == dataset.parent)
            for path in paths:
                if event := self.tasks.get(path):
                    event.set()
                if path.exists():
                    payload = json.loads(path.read_text())
                    if payload.get("state") in ACTIVE:
                        self._write(path, {**payload, "state": "cancelled", "message": "Plate solving stopped."})

    @staticmethod
    def _write(path: Path, payload: dict):
        if not path.parent.exists():
            return
        temporary = path.with_suffix(f".{uuid4().hex}.tmp")
        temporary.write_text(json.dumps(payload, allow_nan=False))
        temporary.replace(path)

    def start(self, dataset: Path, *, calibrated: bool, planet_name: str, api_key: str | None = None,
              reference: dict | None = None, solver: str = "astrometry.net") -> dict:
        planet_name = planet_name.strip()
        key = api_key or os.environ.get("ASTROMETRY_API_KEY", "")
        if solver not in {"auto", "astrometry.net", "astap"}:
            raise ValueError("Choose a supported plate solver.")
        local_available = astap.configuration() is not None
        if solver == "astap" and not local_available:
            raise ValueError("ASTAP is unavailable on the server. Use Astrometry.net instead.")
        if not key and (solver == "astrometry.net" or not local_available):
            raise ValueError("Add an astrometry.net API key to plate solve this image.")
        review = reference or reference_context(dataset)
        path = self._path(dataset, review)
        current = self.status(dataset, review, planet_name=planet_name)
        with self.lock:
            if path in self.tasks:
                if current["state"] in ACTIVE:
                    return current
                self.tasks[path].set()
                self.tasks.pop(path)
            if len(self.tasks) >= 4:
                raise ValueError("Plate solver is busy. Try again shortly; manual selection still works.")
        if current["state"] == "succeeded" and current.get("calibrated") == calibrated:
            return current
        review = reference or reference_context(dataset)
        file = calibrate_reference(dataset, review)[0] if calibrated else dataset / review["reference_file"]
        data, header = read_identification_image(file)
        solve_settings = solve_hints(header, data.shape[1], data.shape[0])
        # Send only pixels: names, emails, observing site and original filename
        # are NOT sent in a FITS header. Pixel geometry is unchanged.
        buffer = io.BytesIO()
        fits.PrimaryHDU(data=data.astype(np.float32)).writeto(buffer)
        content = buffer.getvalue()
        chart = {}
        use_astap = solver in {"auto", "astap"} and local_available
        payload = {"state": "queued", "message": "Starting ASTAP on the server…" if use_astap else "Connecting to astrometry.net…", "calibrated": calibrated,
                   "requested_solver": solver, "solver": "astap" if use_astap else "astrometry.net",
                   "planet_name": planet_name, "catalog_host": planet_name.rsplit(" ", 1)[0].strip(),
                   "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
                   "width": data.shape[1], "height": data.shape[0], "markers": [],
                   "upload_sha256": hashlib.sha256(content).hexdigest(), "started_at": time.time()}
        payload["solve_settings"] = solve_settings
        payload["initial_solve_settings"] = solve_settings.copy()
        if not use_astap and (current.get("error_stage") or current.get("state") == "cancelled" or "interrupted" in current.get("message", "")) \
                and current.get("submission_id") and current.get("upload_sha256") == payload["upload_sha256"] \
                and current.get("initial_solve_settings", current.get("solve_settings", {})) == solve_settings:
            payload["submission_id"] = current["submission_id"]
            payload["solve_settings"] = current.get("solve_settings", solve_settings)
            payload["attempts"] = current.get("attempts", [])
            payload["message"] = "Reconnecting to the existing astrometry.net submission…"
        event = Event()
        with self.lock:
            self.tasks[path] = event
        self._write(path, payload)
        try:
            self.executor.submit(self._solve, path, payload.copy(), content, chart, key, event)
        except RuntimeError:
            with self.lock:
                self.tasks.pop(path, None)
            raise ValueError("Plate solver is restarting. Try again shortly.") from None
        return {**payload, **self.capabilities()}

    def _solve(self, path: Path, payload: dict, content: bytes, chart: dict, api_key: str, event: Event):
        stage = "login"
        def update(**changes):
            with self.lock:
                if event.is_set():
                    raise InterruptedError
                if changes.get("message") and changes["message"] != payload.get("message"):
                    payload["progress"] = [*payload.get("progress", []),
                                           {"at": time.time(), "message": changes["message"]}][-40:]
                payload.update(changes)
                self._write(path, payload)

        try:
            if payload.get("solver") == "astap":
                stage = "astap"
                update(state="solving", message="ASTAP is matching the star field on the server…")
                last_log = ""
                last_update = 0.

                def local_progress(log):
                    nonlocal last_log, last_update
                    now = time.monotonic()
                    if now - last_update >= 1 and (log != last_log or now - last_update >= 5):
                        update(solver_log=log, log_updated_at=time.time(), last_checked_at=time.time())
                        last_log, last_update = log, now

                try:
                    wcs_bytes = astap.solve(content, path.parent, payload["width"], payload["height"],
                                           payload.get("solve_settings", {}), event, local_progress)
                except astap.AstapError as exc:
                    if payload.get("requested_solver") != "auto" or not api_key:
                        suffix = " Add your Astrometry.net key in Setup to enable fallback." if payload.get("requested_solver") == "auto" and not api_key else ""
                        raise PlateSolveError(str(exc) + suffix) from None
                    update(solver="astrometry.net", astap_log=payload.get("solver_log", ""), solver_log=None,
                           message=f"{exc} Falling back to Astrometry.net…")
                else:
                    from .preview import reference_chart
                    chart = reference_chart(path.parent / "dataset", payload["catalog_host"], planet_name=payload["planet_name"])
                    with fits.open(io.BytesIO(wcs_bytes)) as hdul:
                        markers = project_chart(WCS(hdul[0].header), chart, payload["width"], payload["height"])
                    with self.lock:
                        if event.is_set() or not path.parent.exists():
                            raise InterruptedError
                        path.with_suffix(".fits").write_bytes(wcs_bytes)
                    update(state="succeeded", markers=markers, message=chart_projection_message(chart, markers),
                           chart_projection_version=2 if chart else 0, last_checked_at=time.time(),
                           wcs_sha256=hashlib.sha256(wcs_bytes).hexdigest())
                    return
            stage = "login"
            with requests.Session() as client:
                login = _response(client.post(f"{NOVA}/api/login", timeout=(10, 30),
                    data={"request-json": json.dumps({"apikey": api_key})}))
                session = login.get("session")
                if not session:
                    raise PlateSolveError("Astrometry.net API key was not accepted.")
                secrets = (api_key, session)
                api_key = ""  # Never persist the credential or session in status/logs.
                subid = payload.get("submission_id")
                if not subid:
                    stage = "upload"
                    update(state="uploading", message="Sending the reference image to astrometry.net…")
                    settings = {"session": session, "publicly_visible": "n", "allow_commercial_use": "n",
                                "allow_modifications": "n", "tweak_order": 2, "crpix_center": True}
                    settings.update(payload.get("solve_settings", {}))
                    if "center_ra" not in settings:
                        from .preview import reference_chart
                        chart = reference_chart(path.parent / "dataset", payload["catalog_host"], planet_name=payload["planet_name"])
                        try:
                            center = SkyCoord(chart["ra"], chart["dec"], unit=(u.hourangle, u.deg), frame="icrs")
                            if np.isfinite([center.ra.deg, center.dec.deg]).all():
                                scale_max = settings.get("scale_upper", settings.get("scale_est", 0) * 1.25)
                                radius = min(180., max(2., np.hypot(payload["width"], payload["height"]) * scale_max / 7200 + 1.))
                                settings.update(center_ra=float(center.ra.deg), center_dec=float(center.dec.deg), radius=float(radius))
                        except (KeyError, ValueError, TypeError):
                            pass
                    payload["solve_settings"] = {k: v for k, v in settings.items()
                                                 if k not in {"session", "publicly_visible", "allow_commercial_use", "allow_modifications", "tweak_order", "crpix_center"}}
                def upload_attempt(hints):
                    settings = {"session": session, "publicly_visible": "n", "allow_commercial_use": "n",
                                "allow_modifications": "n", "tweak_order": 2, "crpix_center": True, **hints}
                    upload = _response(client.post(f"{NOVA}/api/upload", timeout=(10, 60),
                        data={"request-json": json.dumps(settings)},
                        files={"file": ("reference.fits", content, "application/octet-stream")}))
                    return int(upload["subid"])
                if not subid:
                    subid = upload_attempt(payload.get("solve_settings", {}))
                update(state="solving", submission_id=subid, message="Waiting in astrometry.net’s queue…")
                deadline = time.monotonic() + 900
                log_checked: dict[int, float] = {}
                preview_checked: set[int] = set()
                def get_json(url):
                    for attempt in range(3):
                        try:
                            return _response(client.get(url, timeout=(10, 25)))
                        except PlateSolveError:
                            raise
                        except (requests.RequestException, ValueError):
                            if attempt == 2:
                                raise
                            if event.wait(2 * (attempt + 1)):
                                raise InterruptedError
                while time.monotonic() < deadline:
                    if event.is_set():
                        raise InterruptedError
                    stage = "submission_status"
                    submission = get_json(f"{NOVA}/api/submissions/{subid}")
                    jobs = [int(job) for job in submission.get("jobs", []) if job is not None]
                    failed = []
                    update(job_ids=jobs, last_checked_at=time.time())
                    for job in jobs:
                        stage = "job_status"
                        state = get_json(f"{NOVA}/api/jobs/{job}").get("status")
                        safe_state = state if state in {"success", "failure", "solving"} else "pending"
                        update(job_id=job, job_status=safe_state)
                        if state in {"success", "failure"} or time.monotonic() - log_checked.get(job, float("-inf")) >= 12:
                            log_checked[job] = time.monotonic()
                            log = solver_log(client, job, secrets)
                            if log:
                                update(solver_log=log, log_job_id=job, log_updated_at=time.time())
                        if state in {"success", "failure"} and job not in preview_checked:
                            preview_checked.add(job)
                            preview = detected_sources_preview(client, job, subid)
                            if preview:
                                update(detected_sources_image=preview, detected_sources_job_id=job)
                        if state == "failure":
                            failed.append(job)
                        if state != "success":
                            continue
                        update(message="Solved. Mapping the AAVSO chart onto your image…", job_id=job)
                        if not chart:
                            from .preview import reference_chart
                            chart = reference_chart(path.parent / "dataset", payload["catalog_host"], planet_name=payload["planet_name"])
                        stage = "wcs_download"
                        response = client.get(f"{NOVA}/wcs_file/{job}", timeout=(10, 30))
                        response.raise_for_status()
                        with fits.open(io.BytesIO(response.content)) as hdul:
                            wcs = WCS(hdul[0].header)
                            if not wcs.has_celestial:
                                raise PlateSolveError("Astrometry.net returned no usable sky coordinates.")
                            dimensions = (hdul[0].header.get("IMAGEW"), hdul[0].header.get("IMAGEH"))
                            if all(dimensions) and dimensions != (payload["width"], payload["height"]):
                                raise PlateSolveError("The plate solution does not match this image’s dimensions.")
                        wcs_path = path.with_suffix(".fits")
                        if event.is_set() or not path.parent.exists():
                            raise InterruptedError
                        wcs_path.write_bytes(response.content)
                        markers = project_chart(wcs, chart, payload["width"], payload["height"])
                        update(state="succeeded", markers=markers, message=chart_projection_message(chart, markers),
                               chart_projection_version=2 if chart else 0,
                               wcs_sha256=hashlib.sha256(response.content).hexdigest())
                        return
                    if jobs and len(failed) == len(jobs) and submission.get("processing_finished"):
                        hints = payload.get("solve_settings", {})
                        if hints:
                            # Header hints are fallible: retry identical pixels without scale,
                            # then without position. An unconstrained failure is terminal.
                            relaxed = {k: v for k, v in hints.items() if k in {"center_ra", "center_dec", "radius"}} if "scale_units" in hints else {}
                            attempts = [*payload.get("attempts", []), {"submission_id": subid,
                                        "job_ids": jobs, "solve_settings": hints, "state": "failed"}]
                            message = "No match with header hints. Retrying without the pixel-scale restriction…" if relaxed else "No match with pointing hints. Retrying without scale or position restrictions…"
                            update(state="uploading", attempts=attempts, solve_settings=relaxed, message=message,
                                   job_ids=[], job_id=None, job_status=None, solver_log=None,
                                   log_job_id=None, log_updated_at=None, submission_id=None)
                            stage = "upload"
                            subid = upload_attempt(relaxed)
                            update(state="solving", submission_id=subid)
                            deadline = time.monotonic() + 900
                            continue
                        if "cpu time limit reached" in payload.get("solver_log", "").lower():
                            raise PlateSolveError("Astrometry.net stopped after reaching its solver CPU time limit without a solution. Try the calibrated preview or choose stars manually.")
                        raise PlateSolveError("Astrometry.net reports that all solver jobs failed to find a solution. Try the calibrated preview or choose stars manually.")
                    if jobs:
                        update(message="Astrometry.net is matching the star field…")
                    elif submission.get("processing_started"):
                        update(message="Astrometry.net is processing the image and preparing solver jobs…")
                    if event.wait(4):
                        raise InterruptedError
                raise PlateSolveError("Astrometry.net has not finished after 15 minutes. Try again later or select stars manually.")
        except InterruptedError:
            pass
        except PlateSolveError as exc:
            with self.lock:
                if self.tasks.get(path) is event and not event.is_set():
                    self._write(path, {**payload, "state": "failed", "message": str(exc)})
        except Exception as exc:
            # Do not leak requests, response bodies, API keys or session tokens.
            with self.lock:
                if self.tasks.get(path) is event and not event.is_set():
                    self._write(path, {**payload, "state": "failed", "error_type": type(exc).__name__, "error_stage": stage,
                                      "message": "Could not complete ASTAP plate solving. Use Astrometry.net or select stars manually." if stage == "astap" else "Could not reach astrometry.net. Try again; manual selection still works."})
        finally:
            with self.lock:
                if self.tasks.get(path) is event:
                    self.tasks.pop(path, None)


plate_solver = PlateSolver()
