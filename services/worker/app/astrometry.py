"""Private, asynchronous local-first plate solving; WCS aids star selection."""
from __future__ import annotations

import warnings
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
from .image_orientation import image_chart_geometry
from .catalog_targets import planet_host
from . import astap, local_astrometry

NOVA = "https://nova.astrometry.net"
ACTIVE = {"queued", "uploading", "solving"}
SOLVE_BUDGET_SECONDS = 900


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
    targets = sum(marker.get("kind") == "catalog-target" for marker in markers)
    comparisons = sum(marker.get("kind") == "catalog-comparison" for marker in markers)
    if markers:
        message = f"Plate solved. Catalog positions mapped: {targets} target, {comparisons} comparison guides."
        if chart.get("comparison_catalog_state") == "unavailable":
            message += " AAVSO comparison lookup is unavailable."
        elif not targets:
            message += " The selected target is outside this image or its coordinates are unavailable."
        return message
    if chart.get("ra") is not None and chart.get("dec") is not None:
        return "Plate solved, but no catalog markers fall inside this image. Check the selected planet and reference frame."
    return "Plate solved; catalog lookup is unavailable. No identification guides are available."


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


HEADER_WCS_KEYS = ("wcs_crval1", "wcs_crval2", "wcs_crpix1", "wcs_crpix2", "wcs_cd11", "wcs_cd12", "wcs_cd21", "wcs_cd22")


def header_wcs_hints(header: fits.Header) -> dict:
    """The linear part of a frame's own WCS, for a solver to test against the stars.

    A pipeline's header position is a candidate only: the local solver accepts it when the
    detected stars match its index at that position, exactly as it accepts its own matches.
    """
    if not header.get("CTYPE1") or not header.get("CTYPE2"):
        return {}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            wcs = WCS(header).celestial
        if not wcs.has_celestial or not all(str(kind).split("-SIP")[0].endswith("TAN") for kind in wcs.wcs.ctype):
            return {}
        values = [*wcs.wcs.crval, *wcs.wcs.crpix, *np.asarray(wcs.pixel_scale_matrix, dtype=float).flat]
        scales = np.asarray(proj_plane_pixel_scales(wcs), dtype=float) * 3600
        if not np.isfinite(values).all() or not np.isfinite(scales).all() or not ((scales > 0) & (scales < 1000)).all():
            return {}
        return dict(zip(HEADER_WCS_KEYS, (float(value) for value in values)))
    except (ValueError, TypeError, AttributeError, ArithmeticError):
        return {}


def _response(response: requests.Response, *, authentication: bool = False) -> dict:
    if authentication and response.status_code in (401, 403):
        raise PlateSolveError("Astrometry.net API key was not accepted.")
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise PlateSolveError("Astrometry.net returned an unexpected response. Try again.")
    if payload.get("status") == "error":
        # Nova's raw errors can contain credentials. Never expose them.
        raise PlateSolveError("Astrometry.net API key was not accepted." if authentication else "Astrometry.net rejected this request. Try again.")
    return payload


def solver_log(client, job: int, secrets: tuple[str, ...], *, timeout_seconds: float = 8) -> str | None:
    """Logs are optional: a missing log must never interrupt a solve."""
    try:
        if timeout_seconds <= 0:
            return None
        deadline = time.monotonic() + timeout_seconds
        with client.get(f"{NOVA}/joblog/{job}", timeout=(min(5, timeout_seconds / 2), min(8, timeout_seconds / 2)), stream=True) as response:
            response.raise_for_status()
            if "text/plain" not in response.headers.get("Content-Type", ""):
                return None
            content = bytearray()
            received = 0
            for chunk in response.iter_content(8192):
                content.extend(chunk)
                received += len(chunk)
                # Keep the end of the stream: terminal diagnostics follow progress.
                if len(content) > 262144:
                    del content[:-262144]
                if received >= 4 * 1024 * 1024 or time.monotonic() >= deadline:
                    break
            text = bytes(content).decode("utf-8", errors="replace")
            for secret in secrets:
                if secret:
                    text = text.replace(secret, "[redacted]")
            text = re.sub(r"(?im)^.*(?:apikey|api_key|session|authorization|cookie).*$", "[redacted]", text)
            text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
            return "\n".join(text.splitlines()[-120:])[-16000:]
    except (requests.RequestException, ValueError):
        return None


def detected_sources_preview(client, job: int, submission: int, *, timeout_seconds: float = 8) -> str | None:
    """Source extraction does not require a successful WCS; preview is optional."""
    try:
        if timeout_seconds <= 0:
            return None
        deadline = time.monotonic() + timeout_seconds
        with client.get(f"{NOVA}/extraction_image_display/{job}",
                        headers={"Referer": f"{NOVA}/status/{submission}"},
                        timeout=(min(5, timeout_seconds / 2), min(8, timeout_seconds / 2)), stream=True) as response:
            response.raise_for_status()
            if response.headers.get("Content-Type", "").split(";")[0].strip() != "image/png":
                return None
            content = bytearray()
            for chunk in response.iter_content(8192):
                content.extend(chunk)
                if len(content) > 4 * 1024 * 1024 or time.monotonic() >= deadline:
                    return None
            if not content.startswith(b"\x89PNG\r\n\x1a\n"):
                return None
            return "data:image/png;base64," + base64.b64encode(content).decode("ascii")
    except (requests.RequestException, ValueError):
        return None


class PlateSolver:
    def __init__(self):
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="plate-solve")
        self.catalog_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="plate-catalog")
        self.diagnostics_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="plate-diagnostics")
        self.lock = Lock()
        self.tasks: dict[Path, Event] = {}
        self.catalog_tasks: dict[Path, Event] = {}

    def shutdown(self, wait=True):
        self.executor.shutdown(wait=wait)
        self.catalog_executor.shutdown(wait=wait)
        self.diagnostics_executor.shutdown(wait=wait)

    @staticmethod
    def _path(dataset: Path, reference: dict | None = None) -> Path:
        review = reference or reference_context(dataset)
        identity = json.dumps([review["reference_file"], review["revision"]]).encode()
        return dataset.parent / f"plate-solve-{hashlib.sha256(identity).hexdigest()}.json"

    @staticmethod
    def capabilities() -> dict:
        nova = bool(os.environ.get("ASTROMETRY_API_KEY"))
        local = astap.configuration() is not None
        astrometry = local_astrometry.configuration() is not None
        return {"configured": True, "nova_configured": nova,
                "astap_configured": local, "local_astrometry_configured": astrometry}

    def status(self, dataset: Path, reference: dict | None = None, *, planet_name: str, refresh_catalog: bool = True) -> dict:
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
                or payload.get("reference_file") != review["reference_file"]):
            payload = {"state": "idle", "message": ""}
        if (payload.get("message") == "Could not reach astrometry.net. Try again; manual selection still works."
                and payload.get("submission_id") and payload.get("error_stage") in {"submission_status", "job_status"}):
            payload["message"] = "Image uploaded to Astrometry.net, but its latest solve status could not be checked. The solver may still be running. Retry to reconnect to the existing submission."
        with self.lock:
            if payload["state"] in ACTIVE and path not in self.tasks:
                payload.update(state="failed", message="Plate solving was interrupted. Try again.")
        if (refresh_catalog and payload.get("state") == "failed" and payload.get("submission_id")
                and payload.get("error_stage") in {"submission_status", "job_status", "wcs_download"}
                and time.time() >= payload.get("status_retry_at", 0)):
            with self.lock:
                if path not in self.tasks and len(self.tasks) < 4:
                    event = Event()
                    payload.update(state="solving", status_only=True,
                                   status_recovery_attempts=payload.get("status_recovery_attempts", 0) + 1,
                                   message="Connection interrupted—reconnecting to the existing Astrometry.net submission…")
                    self.tasks[path] = event
                    self._write(path, payload)
                    try:
                        self.executor.submit(self._solve, path, payload.copy(), b"", "", event)
                    except RuntimeError:
                        self.tasks.pop(path, None)
                        payload.update(state="failed", status_retry_at=time.time() + 30)
                        self._write(path, payload)
        if payload.get("planet_name") != planet_name and payload.get("state") == "succeeded" and path.with_suffix(".fits").exists():
            with self.lock:
                if old_catalog := self.catalog_tasks.pop(path, None):
                    old_catalog.set()
                payload.pop("target_position", None)
                payload.update(planet_name=planet_name, catalog_host=planet_host(planet_name) or planet_name,
                               markers=[], catalog_state="pending", catalog_attempts=0, catalog_retry_at=0,
                               chart_projection_version=0, message="Plate solved. Loading catalog positions for the selected planet…")
                self._write(path, payload)
        elif payload.get("planet_name") != planet_name:
            # Keep an in-flight image solve; its original pointing hint stays intact.
            payload = {"state": "idle", "message": ""} if payload.get("state") == "succeeded" else {**payload, "markers": []}
        if refresh_catalog and payload["state"] == "succeeded" and path.with_suffix(".fits").exists():
            payload = self._queue_catalog(path, payload)
        if payload["state"] == "succeeded" and "chart_field" not in payload and path.with_suffix(".fits").is_file():
            # Existing observations already have a solution; never solve again for a chart.
            try:
                payload = {**payload, **image_chart_geometry(fits.getheader(path.with_suffix(".fits")),
                           payload["width"], payload["height"])}
            except (OSError, ValueError, KeyError):
                pass
        return {**payload, **self.capabilities(),
                "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
                "planet_name": planet_name, "catalog_host": planet_host(planet_name) or planet_name}

    def _queue_catalog(self, path, payload, force=False):
        with self.lock:
            if path in self.catalog_tasks:
                return json.loads(path.read_text())
            attempts = payload.get("catalog_attempts", 0)
            if payload.get("catalog_state") == "pending" and attempts >= 3:
                payload = {**payload, "catalog_state": "unavailable", "catalog_retry_at": 0,
                           "message": "Plate solved. Catalog lookup was interrupted; use Retry catalog lookup."}
                self._write(path, payload)
            needs_lookup = payload.get("chart_projection_version", 0) < 4 or payload.get("catalog_state") in {"pending", "unavailable", "partial"}
            if not force and (not needs_lookup or attempts >= 3 or time.time() < payload.get("catalog_retry_at", 0)):
                return payload
            if len(self.catalog_tasks) >= 4:
                return payload
            event = Event()
            payload = {**payload, "catalog_host": planet_host(payload["planet_name"]) or payload["planet_name"], "catalog_state": "pending", "catalog_attempts": 1 if force else attempts+1,
                       "message": "Plate solved. Loading catalog positions…", "catalog_retry_at": 0}
            self._write(path, payload)
            self.catalog_tasks[path] = event
            try:
                self.catalog_executor.submit(self._refresh_catalog, path, payload.copy(), event)
            except RuntimeError:
                self.catalog_tasks.pop(path, None)
                payload.update(catalog_state="unavailable", message="Plate solved. Catalog worker is restarting; retry the catalog lookup.")
                self._write(path, payload)
            return payload

    def _refresh_catalog(self, path, payload, event):
        stage = "wcs"
        position = {}
        try:
            with fits.open(path.with_suffix(".fits")) as hdul:
                wcs = WCS(hdul[0].header)
                if not wcs.has_celestial:
                    raise ValueError("Saved WCS has no celestial coordinates")
            stage = "catalog"
            from .preview import reference_chart, reference_position
            # Positions saved before proper motion was applied are resolved again.
            saved = payload.get("target_position")
            position = saved if saved and "position_epoch" in saved else reference_position(
                path.parent / "dataset", payload["planet_name"], timeout_seconds=8) or saved
            if event.is_set():
                return
            if position:
                # Publish the independently verified target before any slow
                # comparison-chart request. Approximate solver hints are never
                # sufficient to identify the selected planet.
                target_markers = project_chart(wcs, position, payload["width"], payload["height"])
                with self.lock:
                    if self.catalog_tasks.get(path) is event and not event.is_set() and path.exists():
                        latest = json.loads(path.read_text())
                        if (latest.get("state") == "succeeded" and latest.get("planet_name") == payload.get("planet_name")
                                and latest.get("wcs_sha256") == payload.get("wcs_sha256")):
                            comparisons = [marker for marker in latest.get("markers", []) if marker.get("kind") == "catalog-comparison"]
                            self._write(path, {**latest, "target_position": position, "markers": target_markers + comparisons})
            chart = reference_chart(path.parent / "dataset", payload["catalog_host"], planet_name=payload["planet_name"])
            if event.is_set():
                return
            state = "partial" if chart.get("comparison_catalog_state") == "unavailable" else "ready" if chart else "unavailable"
            if position:
                chart = {**chart, **position}
                if state == "unavailable":
                    state = "partial"
                    chart["comparison_catalog_state"] = "unavailable"
            markers = project_chart(wcs, chart, payload["width"], payload["height"])
            changes = {"markers": markers, "catalog_state": state, "chart_projection_version": 4,
                       "catalog_updated_at": time.time(), "message": chart_projection_message(chart, markers)}
        except Exception:
            changes = {"catalog_state": "partial" if position else "unavailable", "chart_projection_version": 4,
                       "message": "Plate solved. Comparison lookup could not complete; retry the catalog lookup." if position
                       else "Plate solved. Catalog lookup could not complete; retry the catalog lookup."}
            if stage == "wcs":
                changes.update(state="failed", markers=[], message="The saved plate solution cannot be read. Start a fresh plate solve with either solver.")
        finally:
            with self.lock:
                if self.catalog_tasks.get(path) is event:
                    if not event.is_set() and path.exists():
                        latest = json.loads(path.read_text())
                        if latest.get("state") == "succeeded" and latest.get("planet_name") == payload.get("planet_name") and latest.get("wcs_sha256") == payload.get("wcs_sha256"):
                            attempts = latest.get("catalog_attempts", 1)
                            retry = time.time() + (10 if attempts == 1 else 30) if changes.get("state") != "failed" and changes["catalog_state"] in {"partial", "unavailable"} and attempts < 3 else 0
                            message = changes["message"]
                            if changes.get("state") != "failed" and changes["catalog_state"] in {"partial", "unavailable"}:
                                message += " Retrying automatically." if retry else " Automatic retries finished; use Retry catalog lookup."
                            self._write(path, {**latest, **changes, "message": message, "catalog_retry_at": retry})
                    self.catalog_tasks.pop(path, None)

    def retry_catalog(self, dataset, reference, *, planet_name):
        current = self.status(dataset, reference, planet_name=planet_name, refresh_catalog=False)
        path = self._path(dataset, reference)
        if current["state"] != "succeeded" or not path.with_suffix(".fits").exists():
            raise ValueError("Plate solve this frame before retrying its catalog lookup")
        return {**self._queue_catalog(path, current, force=True), **self.capabilities()}

    def _completed(self, path, payload, wcs_bytes, event, update):
        markers = []
        with fits.open(io.BytesIO(wcs_bytes)) as hdul:
            wcs = WCS(hdul[0].header)
            geometry = image_chart_geometry(wcs, payload["width"], payload["height"])
            if payload.get("target_position"):
                markers = project_chart(wcs, payload["target_position"], payload["width"], payload["height"])
        with self.lock:
            if event.is_set() or not path.parent.exists():
                raise InterruptedError
            path.with_suffix(".fits").write_bytes(wcs_bytes)
        update(state="succeeded", markers=markers, **geometry, catalog_state="pending", catalog_attempts=1,
               message="Plate solved. Loading catalog positions…", last_checked_at=time.time(),
               solve_elapsed_seconds=max(0., time.time() - payload.get("started_at", time.time())),
               wcs_sha256=hashlib.sha256(wcs_bytes).hexdigest())
        with self.lock:
            if event.is_set():
                raise InterruptedError
            # A status request may already have queued this exact saved result.
            if path in self.catalog_tasks:
                return
            self.catalog_tasks[path] = event
        try:
            self.catalog_executor.submit(self._refresh_catalog, path, payload.copy(), event)
        except RuntimeError:
            with self.lock:
                self.catalog_tasks.pop(path, None)
            update(catalog_state="unavailable", message="Plate solved. Catalog worker is restarting; retry the catalog lookup.")

    def _success_diagnostics(self, path, digest, job, submission, event, secrets):
        """Optional network work cannot delay or overwrite a saved solution."""
        try:
            if event.is_set():
                return
            with requests.Session() as client:
                log = solver_log(client, job, secrets)
                preview = detected_sources_preview(client, job, submission)
            with self.lock:
                if event.is_set() or not path.exists():
                    return
                latest = json.loads(path.read_text())
                if latest.get("state") != "succeeded" or latest.get("wcs_sha256") != digest or latest.get("job_id") != job:
                    return
                if log:
                    latest.update(solver_log=log, log_job_id=job, log_updated_at=time.time())
                if preview:
                    latest.update(detected_sources_image=preview, detected_sources_job_id=job)
                self._write(path, latest)
        except Exception:
            # The result has already succeeded; diagnostics are best effort.
            pass

    def _live_log(self, path, job, event, secrets):
        try:
            if event.is_set():
                return
            with requests.Session() as client:
                log = solver_log(client, job, secrets)
            if not log:
                return
            with self.lock:
                if event.is_set() or not path.exists() or self.tasks.get(path) is not event:
                    return
                latest = json.loads(path.read_text())
                if latest.get("state") in ACTIVE and latest.get("job_id") == job and latest.get("job_status") == "solving":
                    self._write(path, {**latest, "solver_log": log, "log_job_id": job, "log_updated_at": time.time()})
        except Exception:
            pass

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
                        "planet_name": planet_name, "catalog_host": planet_host(planet_name) or planet_name}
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
            paths.update(path for path in [*self.tasks, *self.catalog_tasks] if path.parent == dataset.parent)
            for path in paths:
                if event := self.tasks.get(path):
                    event.set()
                if event := self.catalog_tasks.get(path):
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
              reference: dict | None = None, solver: str = "auto", force: bool = False) -> dict:
        planet_name = planet_name.strip()
        key = api_key or os.environ.get("ASTROMETRY_API_KEY", "")
        if solver not in {"auto", "astrometry.net", "astap", "local-astrometry.net"}:
            raise ValueError("Choose a supported plate solver.")
        local_available = astap.configuration() is not None
        astrometry_available = local_astrometry.configuration() is not None
        if solver == "astap" and not local_available:
            raise ValueError("ASTAP is unavailable. Use Astrometry.net instead.")
        if solver == "local-astrometry.net" and not astrometry_available:
            raise ValueError("Local Astrometry.net is unavailable. Choose Automatic or Astrometry.net (online).")
        if not key and solver == "astrometry.net":
            raise ValueError("Add an astrometry.net API key to plate solve this image.")
        review = reference or reference_context(dataset)
        path = self._path(dataset, review)
        current = self.status(dataset, review, planet_name=planet_name, refresh_catalog=False)
        with self.lock:
            for old_path, old_event in list(self.tasks.items()):
                if old_path != path and old_path.parent == path.parent:
                    old_event.set()
                    self.tasks.pop(old_path, None)
                    if old_path.exists():
                        previous = json.loads(old_path.read_text())
                        if previous.get("state") in ACTIVE:
                            self._write(old_path, {**previous, "state": "cancelled", "superseded": True,
                                "message": "Stopped because another reference frame was selected."})
                    if catalog_event := self.catalog_tasks.pop(old_path, None):
                        catalog_event.set()
            if path in self.tasks:
                if current["state"] in ACTIVE and not force and current.get("calibrated", False) == calibrated and (solver == "auto" or current.get("solver") == solver):
                    return current
                self.tasks[path].set()
                self.tasks.pop(path)
            if len(self.tasks) >= 4:
                raise ValueError("Plate solver is busy. Try again shortly; manual selection still works.")
        if not force and current["state"] == "succeeded" and current.get("calibrated") == calibrated and (solver == "auto" or current.get("solver") == solver):
            return current
        review = reference or reference_context(dataset)
        report = {}
        if calibrated:
            file, report = calibrate_reference(dataset, review)
        else:
            file = dataset / review["reference_file"]
        data, header = read_identification_image(file, calibrated=calibrated)
        geometry_preserved = not calibrated or report.get("resampled") is False
        if (not force and current.get("state") == "succeeded" and current.get("geometry_preserved")
                and geometry_preserved and path.with_suffix(".fits").is_file()
                and (current.get("width"), current.get("height")) == (data.shape[1], data.shape[0])
                and (solver == "auto" or current.get("solver") == solver)):
            with self.lock:
                latest = json.loads(path.read_text())
                if (latest.get("state") == "succeeded" and latest.get("wcs_sha256") == current.get("wcs_sha256")
                        and latest.get("started_at") == current.get("started_at")):
                    latest.update(calibrated=calibrated)
                    self._write(path, latest)
                    return {**latest, **self.capabilities()}
        solve_settings = solve_hints(header, data.shape[1], data.shape[0])
        if header.get("DATE-OBS"):
            solve_settings["date_obs"] = str(header["DATE-OBS"])
        # Send only pixels: names, emails, observing site and original filename
        # are NOT sent in a FITS header. Pixel geometry is unchanged.
        buffer = io.BytesIO()
        fits.PrimaryHDU(data=data.astype(np.float32)).writeto(buffer)
        content = buffer.getvalue()
        skip_astap = solver == "auto" and local_available and astrometry_available and data.shape[0] < astap.MIN_AUTO_HEIGHT
        use_astap = solver in {"auto", "astap"} and local_available and not skip_astap
        if use_astap:
            engine, message = "astap", "Starting ASTAP…"
        elif solver in {"auto", "local-astrometry.net"} and astrometry_available:
            engine, message = "local-astrometry.net", "Starting local Astrometry.net…"
        elif key:
            engine, message = "astrometry.net", "Connecting to astrometry.net…"
        else:
            engine, message = "gaia-pattern", "Matching reference stars…"
        payload = {"state": "queued", "message": message, "calibrated": calibrated,
                   "requested_solver": solver, "solver": engine, "geometry_preserved": geometry_preserved,
                   "planet_name": planet_name, "catalog_host": planet_host(planet_name) or planet_name,
                   "reference_file": review["reference_file"], "frame_review_revision": review["revision"],
                   "width": data.shape[1], "height": data.shape[0], "markers": [],
                   "upload_sha256": hashlib.sha256(content).hexdigest(), "started_at": time.time()}
        payload["solve_settings"] = solve_settings
        # Kept apart from solve_settings: those are also sent to nova.astrometry.net.
        payload["header_wcs"] = header_wcs_hints(header)
        payload["initial_solve_settings"] = solve_settings.copy()
        if skip_astap:
            payload["message"] = "Starting local Astrometry.net for this small image…"
            payload["astap_skip_reason"] = "Image height is below ASTAP's reliable minimum; using the local fallback."
        if not force and engine == "astrometry.net" and (current.get("error_stage") or current.get("state") == "cancelled" or "interrupted" in current.get("message", "")) \
                and current.get("submission_id") and current.get("upload_sha256") == payload["upload_sha256"] \
                and current.get("initial_solve_settings", current.get("solve_settings", {})) == solve_settings:
            payload["submission_id"] = current["submission_id"]
            payload["started_at"] = current.get("started_at", payload["started_at"])
            payload["solve_settings"] = current.get("solve_settings", solve_settings)
            payload["attempts"] = current.get("attempts", [])
            payload["message"] = "Reconnecting to the existing astrometry.net submission…"
        event = Event()
        with self.lock:
            if old_catalog := self.catalog_tasks.pop(path, None):
                old_catalog.set()
            self.tasks[path] = event
        self._write(path, payload)
        try:
            self.executor.submit(self._solve, path, payload.copy(), content, key, event)
        except RuntimeError:
            with self.lock:
                self.tasks.pop(path, None)
            raise ValueError("Plate solver is restarting. Try again shortly.") from None
        return {**payload, **self.capabilities()}

    def _solve(self, path: Path, payload: dict, content: bytes, api_key: str, event: Event):
        stage = "login"
        def update(**changes):
            with self.lock:
                if event.is_set():
                    raise InterruptedError
                # Live diagnostics use another thread. Preserve their newer log
                # when the solver next saves its in-memory progress snapshot.
                if path.exists():
                    latest = json.loads(path.read_text())
                    if (latest.get("started_at") == payload.get("started_at")
                            and latest.get("solver") == payload.get("solver")
                            and latest.get("job_id") == payload.get("job_id")
                            and (latest.get("log_updated_at") or 0) > (payload.get("log_updated_at") or 0)):
                        payload.update({key: latest[key] for key in ("solver_log", "log_job_id", "log_updated_at") if key in latest})
                if changes.get("message") and changes["message"] != payload.get("message"):
                    payload["progress"] = [*payload.get("progress", []),
                                           {"at": time.time(), "message": changes["message"]}][-40:]
                payload.update(changes)
                self._write(path, payload)

        last_log, last_update = "", 0.

        def local_progress(log):
            nonlocal last_log, last_update
            now = time.monotonic()
            if now - last_update >= 1 and (log != last_log or now - last_update >= 5):
                update(solver_log=log, log_updated_at=time.time(), last_checked_at=time.time())
                last_log, last_update = log, now

        try:
            remaining = 300 if payload.get("status_only") else max(0., SOLVE_BUDGET_SECONDS - (time.time() - payload["started_at"]))
            deadline = time.monotonic() + remaining
            if time.monotonic() >= deadline:
                raise PlateSolveError("Plate solving reached its total 15-minute time limit.")
            def network_timeout(connect, read):
                if event.is_set():
                    raise InterruptedError
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PlateSolveError("Plate solving reached its total 15-minute time limit.")
                return min(connect, remaining / 2), min(read, remaining / 2)
            # Resolve a position independently of the slower comparison catalogs.
            # Header hints remain fallible; local Astrometry.net relaxes them.
            hints = payload.get("solve_settings", {}).copy()
            if "center_ra" not in hints and not payload.get("submission_id"):
                from .preview import reference_position
                position = reference_position(path.parent / "dataset", payload["planet_name"],
                                              timeout_seconds=min(2, max(.001, deadline - time.monotonic())))
                if position:
                    payload["target_position"] = position
                    scale_max = hints.get("scale_upper", hints.get("scale_est", 0) * 1.25)
                    radius = min(180., max(2., np.hypot(payload["width"], payload["height"]) * scale_max / 7200 + 1.))
                    hints.update(center_ra=position["ra"], center_dec=position["dec"], radius=float(radius))
            payload["solve_settings"] = hints
            if payload.get("requested_solver") == "auto":
                from .guided_astrometry import solve as guided_solve, NoGuidedSolution
                try:
                    update(state="solving", message="Matching reference stars…")
                    with fits.open(io.BytesIO(content)) as image:
                        guided_header, metrics = guided_solve(image[0].data, image[0].header, payload["planet_name"], event, hints=hints)
                    buffer = io.BytesIO()
                    fits.PrimaryHDU(header=guided_header).writeto(buffer)
                except (NoGuidedSolution, requests.RequestException, OSError, ValueError):
                    pass
                else:
                    update(solver="gaia-pattern", **metrics)
                    self._completed(path, payload, buffer.getvalue(), event, update)
                    return
            local_available = local_astrometry.configuration() is not None
            if payload.get("solver") == "astap":
                stage = "astap"
                update(state="solving", message="ASTAP is matching the star field…")
                try:
                    wcs_bytes = astap.solve(content, path.parent, payload["width"], payload["height"],
                                           hints, event, local_progress,
                                           timeout_seconds=min(30 if local_available and payload.get("requested_solver") == "auto" else 120,
                                                               max(0., deadline - time.monotonic())))
                except astap.AstapError as exc:
                    if payload.get("requested_solver") != "auto" or not (api_key or local_available):
                        suffix = " Add your Astrometry.net key in Setup to enable fallback." if payload.get("requested_solver") == "auto" and not api_key else ""
                        raise PlateSolveError(str(exc) + suffix) from None
                    update(solver="local-astrometry.net" if local_available else "astrometry.net",
                           astap_log=payload.get("solver_log", ""), solver_log=None,
                           message=f"{exc} Falling back to {'local Astrometry.net' if local_available else 'Astrometry.net'}…")
                else:
                    self._completed(path, payload, wcs_bytes, event, update)
                    return
            if payload.get("solver") == "local-astrometry.net":
                stage = "local_astrometry"
                update(state="solving", message="Local Astrometry.net is matching the star field…")
                last_log, last_update = "", 0.
                try:
                    wcs_bytes = local_astrometry.solve(content, path.parent, payload["width"], payload["height"],
                        {**hints, **payload.get("header_wcs", {})}, event, local_progress,
                        timeout_seconds=min(300, max(0., deadline - time.monotonic())))
                except local_astrometry.LocalAstrometryError as exc:
                    if payload.get("requested_solver") != "auto" or not api_key:
                        raise PlateSolveError(str(exc)) from None
                    update(solver="astrometry.net", local_astrometry_log=payload.get("solver_log", ""), solver_log=None,
                           message=f"{exc} Falling back to Astrometry.net online…")
                else:
                    self._completed(path, payload, wcs_bytes, event, update)
                    return
            if payload.get("solver") == "gaia-pattern":
                raise PlateSolveError("No verified catalog pattern was found. Select the target manually or configure another plate solver.")
            stage = "login"
            if time.monotonic() >= deadline:
                raise PlateSolveError("Plate solving reached its total 15-minute time limit.")
            with requests.Session() as client:
                session = None
                secrets = ()
                if not payload.get("status_only"):
                    login = _response(client.post(f"{NOVA}/api/login", timeout=network_timeout(10, 30),
                        data={"request-json": json.dumps({"apikey": api_key})}), authentication=True)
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
                    payload["solve_settings"] = {k: v for k, v in settings.items()
                                                 if k not in {"session", "publicly_visible", "allow_commercial_use", "allow_modifications", "tweak_order", "crpix_center"}}
                def upload_attempt(hints):
                    if time.monotonic() >= deadline:
                        raise PlateSolveError("Plate solving reached its total 15-minute time limit.")
                    settings = {"session": session, "publicly_visible": "n", "allow_commercial_use": "n",
                                "allow_modifications": "n", "tweak_order": 2, "crpix_center": True, **hints}
                    upload = _response(client.post(f"{NOVA}/api/upload", timeout=network_timeout(10, 60),
                        data={"request-json": json.dumps(settings)},
                        files={"file": ("reference.fits", content, "application/octet-stream")}))
                    return int(upload["subid"])
                if not subid:
                    subid = upload_attempt(payload.get("solve_settings", {}))
                update(state="solving", submission_id=subid, message="Waiting in astrometry.net’s queue…")
                log_checked: dict[int, float] = {}
                preview_checked: set[int] = set()
                def get_json(url):
                    for attempt in range(3):
                        try:
                            return _response(client.get(url, timeout=network_timeout(10, 25)))
                        except PlateSolveError:
                            raise
                        except (requests.RequestException, ValueError):
                            if attempt == 2:
                                raise
                            if event.wait(min(2 * (attempt + 1), max(0, deadline - time.monotonic()))):
                                raise InterruptedError
                while time.monotonic() < deadline:
                    if event.is_set():
                        raise InterruptedError
                    stage = "submission_status"
                    submission = get_json(f"{NOVA}/api/submissions/{subid}")
                    jobs = [int(job) for job in submission.get("jobs", []) if job is not None]
                    failed = []
                    update(job_ids=jobs, last_checked_at=time.time())
                    stage = "job_status"
                    job_states = [(job, get_json(f"{NOVA}/api/jobs/{job}").get("status")) for job in jobs]
                    # A failed job's optional diagnostics must not delay a
                    # successful sibling job in the same remote submission.
                    for job, state in sorted(job_states, key=lambda entry: entry[1] != "success"):
                        safe_state = state if state in {"success", "failure", "solving"} else "pending"
                        update(job_id=job, job_status=safe_state)
                        if state == "success":
                            # WCS is the useful result. Optional diagnostics must
                            # never stand between a successful match and saving it.
                            update(message="Astrometry.net found a match. Downloading sky coordinates…", job_id=job)
                            stage = "wcs_download"
                            response = client.get(f"{NOVA}/wcs_file/{job}", timeout=network_timeout(10, 30))
                            response.raise_for_status()
                            with fits.open(io.BytesIO(response.content)) as hdul:
                                wcs = WCS(hdul[0].header)
                                if not wcs.has_celestial:
                                    raise PlateSolveError("Astrometry.net returned no usable sky coordinates.")
                                dimensions = (hdul[0].header.get("IMAGEW"), hdul[0].header.get("IMAGEH"))
                                if all(dimensions) and dimensions != (payload["width"], payload["height"]):
                                    raise PlateSolveError("The plate solution does not match this image’s dimensions.")
                            self._completed(path, payload, response.content, event, update)
                            try:
                                self.diagnostics_executor.submit(self._success_diagnostics, path, payload["wcs_sha256"], job, subid, event, secrets)
                            except RuntimeError:
                                pass
                            return
                        if state == "failure":
                            log_checked[job] = time.monotonic()
                            log = solver_log(client, job, secrets, timeout_seconds=min(8, max(0, deadline - time.monotonic())))
                            if log:
                                update(solver_log=log, log_job_id=job, log_updated_at=time.time())
                        elif time.monotonic() - log_checked.get(job, float("-inf")) >= 12:
                            log_checked[job] = time.monotonic()
                            try:
                                self.diagnostics_executor.submit(self._live_log, path, job, event, secrets)
                            except RuntimeError:
                                pass
                        if state in {"success", "failure"} and job not in preview_checked:
                            preview_checked.add(job)
                            preview = detected_sources_preview(client, job, subid, timeout_seconds=min(8, max(0, deadline - time.monotonic())))
                            if preview:
                                update(detected_sources_image=preview, detected_sources_job_id=job)
                        if state == "failure":
                            failed.append(job)
                    if jobs and len(failed) == len(jobs) and submission.get("processing_finished"):
                        hints = payload.get("solve_settings", {})
                        if hints and not payload.get("status_only"):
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
                            continue
                        if "cpu time limit reached" in (payload.get("solver_log") or "").lower():
                            raise PlateSolveError("Astrometry.net stopped after reaching its solver CPU time limit without a solution. Try the calibrated preview or choose stars manually.")
                        raise PlateSolveError("No matching star field found. Try the calibrated preview or choose stars manually.")
                    if jobs:
                        update(message="Astrometry.net is matching the star field…")
                    elif submission.get("processing_started"):
                        update(message="Astrometry.net is processing the image and preparing solver jobs…")
                    if event.wait(min(4, max(0, deadline - time.monotonic()))):
                        raise InterruptedError
                if payload.get("status_only"):
                    raise requests.Timeout("Status recovery window elapsed")
                raise PlateSolveError("Astrometry.net has not finished after 15 minutes. Try again later or select stars manually.")
        except InterruptedError:
            pass
        except PlateSolveError as exc:
            with self.lock:
                if self.tasks.get(path) is event and not event.is_set():
                    self._write(path, {**payload, "state": "failed", "error_stage": None, "error_type": None, "message": str(exc)})
        except Exception as exc:
            # Do not leak requests, response bodies, API keys or session tokens.
            if stage == "local_astrometry":
                message = "Could not complete local Astrometry.net plate solving. Choose another solver or select stars manually."
            elif stage == "astap":
                message = "Could not complete ASTAP plate solving. Use Astrometry.net or select stars manually."
            elif payload.get("submission_id") and stage in {"submission_status", "job_status"}:
                message = "Image uploaded to Astrometry.net, but its latest solve status could not be checked. The solver may still be running. Retry to reconnect to the existing submission."
            elif stage == "wcs_download":
                message = "Astrometry.net solved this frame, but the plate solution could not be downloaded. Retry to reconnect to the existing submission."
            elif isinstance(exc, requests.RequestException):
                message = "Could not complete the Astrometry.net connection. Try again; manual selection still works."
            else:
                message = "Could not process the Astrometry.net response. Try again; manual selection still works."
            with self.lock:
                if self.tasks.get(path) is event and not event.is_set():
                    self._write(path, {**payload, "state": "failed", "error_type": type(exc).__name__, "error_stage": stage,
                                      "status_retry_at": time.time() + min(300, 30 * 2 ** min(payload.get("status_recovery_attempts", 0), 4)),
                                      "message": message})
        finally:
            with self.lock:
                if self.tasks.get(path) is event:
                    self.tasks.pop(path, None)


plate_solver = PlateSolver()
