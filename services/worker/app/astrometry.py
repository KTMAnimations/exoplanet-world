"""Private, asynchronous Nova plate solving; WCS only aids star selection."""
from __future__ import annotations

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

from .calibration import calibrate_reference, read_image
from .reference_context import reference_context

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
            coordinate = SkyCoord(entry["ra"], entry["dec"], unit=(u.hourangle, u.deg), frame="icrs")
            x, y = wcs.celestial.world_to_pixel(coordinate)
            if np.isfinite([x, y]).all() and 0 <= x < width and 0 <= y < height:
                markers.append({"pixel": [float(x), float(y)], "label": str(entry["label"])[:32],
                                "kind": entry["kind"], "ra": float(coordinate.ra.deg), "dec": float(coordinate.dec.deg)})
        except (ValueError, TypeError, KeyError):
            continue
    return markers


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
                if len(content) >= 262144:
                    break
            text = bytes(content[:262144]).decode("utf-8", errors="replace")
            for secret in secrets:
                if secret:
                    text = text.replace(secret, "[redacted]")
            text = re.sub(r"(?im)^.*(?:apikey|api_key|session|authorization|cookie).*$", "[redacted]", text)
            text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
            return "\n".join(text.splitlines()[-120:])[-16000:]
    except (requests.RequestException, ValueError):
        return None


class PlateSolver:
    def __init__(self):
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="plate-solve")
        self.lock = Lock()
        self.tasks: dict[Path, Event] = {}

    @staticmethod
    def _path(dataset: Path) -> Path:
        return dataset.parent / "plate-solve.json"

    def status(self, dataset: Path, reference: dict | None = None, *, planet_name: str) -> dict:
        planet_name = planet_name.strip()
        path = self._path(dataset)
        review = reference or reference_context(dataset)
        payload = json.loads(path.read_text()) if path.exists() else {"state": "idle", "message": ""}
        if (payload.get("frame_review_revision") != review["revision"]
                or payload.get("reference_file") != review["reference_file"]
                or payload.get("planet_name") != planet_name):
            payload = {"state": "idle", "message": ""}
        with self.lock:
            if payload["state"] in ACTIVE and path not in self.tasks:
                payload.update(state="failed", message="Plate solving was interrupted. Try again.")
        return {**payload, "configured": bool(os.environ.get("ASTROMETRY_API_KEY")),
                "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
                "planet_name": planet_name, "catalog_host": planet_name.rsplit(" ", 1)[0].strip()}

    def cancel(self, dataset: Path, reference: dict | None = None, *, planet_name: str) -> dict:
        planet_name = planet_name.strip()
        path = self._path(dataset)
        review = reference or reference_context(dataset)
        # A stale browser must not cancel the solve of a different reference.
        current = self.status(dataset, review, planet_name=planet_name)
        if current["state"] not in ACTIVE:
            return current
        with self.lock:
            latest = json.loads(path.read_text()) if path.exists() else {}
            if (latest.get("reference_file") != review["reference_file"]
                    or latest.get("frame_review_revision") != review["revision"]
                    or latest.get("planet_name") != planet_name):
                return {"state": "idle", "message": "", "configured": bool(os.environ.get("ASTROMETRY_API_KEY")),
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
        path = self._path(dataset)
        with self.lock:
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

    def start(self, dataset: Path, *, calibrated: bool, planet_name: str, api_key: str | None = None, reference: dict | None = None) -> dict:
        planet_name = planet_name.strip()
        key = api_key or os.environ.get("ASTROMETRY_API_KEY", "")
        if not key:
            raise ValueError("Add an astrometry.net API key to plate solve this image.")
        path = self._path(dataset)
        current = self.status(dataset, reference, planet_name=planet_name)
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
        data, header = read_image(file)
        solve_settings = {}
        try:
            scale = float(header.get("IM_SCALE", 0))
            if np.isfinite(scale) and 0 < scale < 1000:
                solve_settings = {"scale_units": "arcsecperpix", "scale_type": "ev", "scale_est": scale, "scale_err": 25}
        except (ValueError, TypeError):
            pass
        # Send only pixels: names, emails, observing site and original filename
        # are NOT sent in a FITS header. Pixel geometry is unchanged.
        buffer = io.BytesIO()
        fits.PrimaryHDU(data=data.astype(np.float32)).writeto(buffer)
        content = buffer.getvalue()
        chart = {}
        payload = {"state": "queued", "message": "Connecting to astrometry.net…", "calibrated": calibrated,
                   "planet_name": planet_name, "catalog_host": planet_name.rsplit(" ", 1)[0].strip(),
                   "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
                   "width": data.shape[1], "height": data.shape[0], "markers": [],
                   "upload_sha256": hashlib.sha256(content).hexdigest(), "started_at": time.time()}
        payload["solve_settings"] = solve_settings
        if (current.get("error_stage") or current.get("state") == "cancelled" or "interrupted" in current.get("message", "")) \
                and current.get("submission_id") and current.get("upload_sha256") == payload["upload_sha256"]:
            payload["submission_id"] = current["submission_id"]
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
        return {**payload, "configured": bool(os.environ.get("ASTROMETRY_API_KEY"))}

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
                    upload = _response(client.post(f"{NOVA}/api/upload", timeout=(10, 60),
                        data={"request-json": json.dumps(settings)},
                        files={"file": ("reference.fits", content, "application/octet-stream")}))
                    subid = int(upload["subid"])
                update(state="solving", submission_id=subid, message="Waiting in astrometry.net’s queue…")
                deadline = time.monotonic() + 900
                log_checked: dict[int, float] = {}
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
                        if time.monotonic() - log_checked.get(job, float("-inf")) >= 12:
                            log_checked[job] = time.monotonic()
                            log = solver_log(client, job, secrets)
                            if log:
                                update(solver_log=log, log_job_id=job, log_updated_at=time.time())
                        if state == "failure":
                            failed.append(job)
                        if state != "success":
                            continue
                        update(message="Solved. Mapping the AAVSO chart onto your image…", job_id=job)
                        if not chart:
                            from .preview import reference_chart
                            chart = reference_chart(path.parent / "dataset", payload["catalog_host"])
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
                        wcs_path = path.parent / "reference-wcs.fits"
                        if event.is_set() or not path.parent.exists():
                            raise InterruptedError
                        wcs_path.write_bytes(response.content)
                        markers = project_chart(wcs, chart, payload["width"], payload["height"])
                        update(state="succeeded", markers=markers, message="Plate solved. Check the catalog markers against the visible stars." if markers else "Plate solved; chart coordinates are unavailable. Match stars manually.",
                               wcs_sha256=hashlib.sha256(response.content).hexdigest())
                        return
                    if jobs and len(failed) == len(jobs) and submission.get("processing_finished"):
                        raise PlateSolveError("Astrometry.net could not solve this frame. Try the calibrated preview or choose stars manually.")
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
                                      "message": "Could not reach astrometry.net. Try again; manual selection still works."})
        finally:
            with self.lock:
                if self.tasks.get(path) is event:
                    self.tasks.pop(path, None)


plate_solver = PlateSolver()
