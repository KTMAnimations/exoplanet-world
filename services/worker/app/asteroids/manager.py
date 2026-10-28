"""One persistent, bounded archive queue. Reviews are isolated by account."""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
from pathlib import Path
import shutil
import threading
from uuid import UUID, uuid4

from .archive import ArchiveError, SOURCE_URL, field_query, normalize, query
from .linker import associate
from .images import IMAGE_VERSION, prepare_images
from ..rubin.storage import atomic_json, digest, file_hash, now, read_json

DATA = Path(__file__).parent / "data"


class Cancelled(Exception):
    pass


class AsteroidManager:
    def __init__(self, observations_busy=lambda: False, *, root=None):
        self.root = Path(root) if root else Path(os.environ.get("EXOPLANET_WORLD_WORK_ROOT", os.environ.get("EXORELAY_WORK_ROOT", "/work"))) / "asteroids"
        self.observations_busy = observations_busy
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        self.thread, self.lease = None, None
        self.active_paths = set()

    def directory(self, owner, job=None):
        base = self.root / str(UUID(str(owner)))
        return base / str(UUID(str(job))) if job else base

    def catalog(self):
        return read_json(DATA / "sequences.json", {"items": []})

    def benchmark(self):
        return read_json(DATA / "benchmark.json", {"state": "not_run"})

    def jobs(self, owner):
        return sorted([read_json(p) for p in self.directory(owner).glob("*/job.json")], key=lambda j: j["created_at"], reverse=True)

    def get(self, owner, job):
        path = self.directory(owner, job)
        record = read_json(path / "job.json")
        if not record:
            raise ArchiveError("Sequence not found")
        result = read_json(path / "result.json")
        reviews = read_json(path / "reviews.json", {})
        if result:
            result = {**result, "tracks": [{**t, "review": reviews.get(t["id"]),
                "images": self._image_state(path / t["id"])} for t in result["tracks"]]}
        return {**record, "result": result, "field_manifest": read_json(path / "field-manifest.json")}

    @staticmethod
    def _image_state(path):
        state = read_json(path / "images.json", {"state": "not_loaded"})
        if state.get("state") == "unavailable" and state.get("version", 1) < IMAGE_VERSION:
            return {"state": "not_loaded"}
        return state

    def create(self, owner, dataset=None, *, search=None):
        with self.lock:
            if not self.thread or not self.thread.is_alive():
                raise ArchiveError("The asteroid worker is starting; retry in a moment")
            if search is not None:
                from .fields import validate
                search = validate(search)
                dataset = f"pixels-{search['date']}-{digest(search)[:12]}"
            elif dataset not in {r["id"] for r in self.catalog()["items"]}:
                raise ArchiveError("Choose a sequence from the archive list")
            existing = self.jobs(owner)
            if any(j["dataset"] == dataset and j["state"] != "failed" for j in existing):
                return next(j for j in existing if j["dataset"] == dataset and j["state"] != "failed")
            if len(existing) >= 10:
                raise ArchiveError("Keep at most ten sequences in this workspace; export and remove an older sequence first")
            pending = [p for p in self.root.glob("*/*/job.json") if read_json(p)["state"] in {"queued", "running"}]
            if len(pending) >= 10:
                raise ArchiveError("The archive queue is full; retry later")
            if shutil.disk_usage(self.root).free < 1024**3:
                raise ArchiveError("The worker needs more free storage before loading another sequence")
            job = str(uuid4())
            record = {"id": job, "dataset": dataset, "state": "queued", "message": "Waiting for the archive worker", "created_at": now()}
            if search is not None:
                record.update(mode="images", search=search)
            atomic_json(self.directory(owner, job) / "job.json", record)
            return record

    def _update(self, path, **values):
        atomic_json(path / "job.json", {**read_json(path / "job.json"), **values, "updated_at": now()})

    def action(self, owner, job, action):
        with self.lock:
            record = self.get(owner, job)
            path = self.directory(owner, job)
            if action == "retry":
                incomplete_check = record.get("mode") == "images" and record["state"] == "ready" and bool((record.get("result") or {}).get("known_object_failures"))
                if record["state"] not in {"failed", "cancelled"} and not incomplete_check:
                    raise ArchiveError("Only an interrupted or failed sequence can be retried")
                self._update(path, state="queued", message="Waiting to retry archive retrieval")
            elif action == "cancel":
                self._update(path, state="cancelled", message="Stopped; saved evidence is retained")
            return self.get(owner, job)

    def review(self, owner, job, track, decision, *, observer_code, reviewer_id):
        with self.lock:
            result = self.get(owner, job).get("result")
            if not result or track not in {t["id"] for t in result["tracks"]}:
                raise ArchiveError("Candidate not found")
            path = self.directory(owner, job) / "reviews.json"
            reviews = read_json(path, {})
            if reviewer_id != owner:
                raise ArchiveError("Reviewer must be the authenticated account")
            if not re.fullmatch(r"[A-Z0-9]{1,10}", observer_code):
                raise ArchiveError("A valid AAVSO observer code is required")
            previous = reviews.get(track)
            current = {"decision": decision, "observer_code": observer_code, "reviewer_id": reviewer_id}
            if previous and all(previous.get(key) == value for key, value in current.items()):
                return previous
            history = list((previous or {}).get("history", []))
            if previous:
                history.append({key: value for key, value in previous.items() if key != "history"})
            reviews[track] = {**current, "updated_at": now(), "history": history}
            atomic_json(path, reviews)
            return reviews[track]

    def images(self, owner, job, track):
        with self.lock:
            record = self.get(owner, job)
            if record["state"] != "ready" or track not in {t["id"] for t in (record.get("result") or {}).get("tracks", [])}:
                raise ArchiveError("Candidate not found or sequence is not ready")
            path = self.directory(owner, job)
            existing = read_json(path / track / "images.json", {})
            if existing.get("state") in {"ready", "queued", "loading"}:
                return existing
            state = {"state": "queued", "message": "Waiting to retrieve original exposures"}
            atomic_json(path / track / "images.json", state)
            return state

    def delete(self, owner, job):
        with self.lock:
            record = self.get(owner, job)
            if self.directory(owner, job) in self.active_paths or record["state"] in {"running", "queued"} or any(t.get("images", {}).get("state") in {"queued", "loading"} for t in (record.get("result") or {}).get("tracks", [])):
                raise ArchiveError("Wait for archive retrieval to finish before removing this sequence")
            shutil.rmtree(self.directory(owner, job))
            return {"removed": True}

    def start(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.lease = (self.root / ".supervisor.lock").open("a")
            try:
                fcntl.flock(self.lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.lease.close(); self.lease = None
                return
            for path in self.root.glob("*/*/job.json"):
                if read_json(path)["state"] == "running":
                    self._update(path.parent, state="queued", message="Resuming after worker restart")
            for path in self.root.glob("*/*/*/images.json"):
                if read_json(path).get("state") == "loading":
                    atomic_json(path, {"state": "queued", "message": "Resuming image retrieval"})
            self.stopping.clear()
            self.thread = threading.Thread(target=self._loop, name="asteroid-archive", daemon=True)
            self.thread.start()

    def stop(self):
        self.stopping.set()
        if self.thread:
            self.thread.join(timeout=70)
        if self.lease and (not self.thread or not self.thread.is_alive()):
            self.lease.close(); self.lease = None

    def checkpoint(self, path):
        if self.stopping.is_set() or read_json(path / "job.json")["state"] == "cancelled":
            raise Cancelled()
        while self.observations_busy():
            if self.stopping.wait(1):
                raise Cancelled()
            if read_json(path / "job.json")["state"] == "cancelled":
                raise Cancelled()
        size = sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
        if size > 2 * 1024**3 or shutil.disk_usage(self.root).free < 512 * 1024**2:
            raise ArchiveError("Image retrieval paused at the storage limit; existing evidence is retained")

    def _loop(self):
        while not self.stopping.wait(1):
            try:
                if self.observations_busy():
                    continue
                jobs = sorted(self.root.glob("*/*/job.json"), key=lambda p: read_json(p)["created_at"])
                queued = next((p.parent for p in jobs if read_json(p)["state"] == "queued"), None)
                if queued:
                    with self.lock:
                        self.active_paths.add(queued)
                    try:
                        self._run(queued)
                    finally:
                        with self.lock:
                            self.active_paths.discard(queued)
                    continue
                images = next((p for p in sorted(self.root.glob("*/*/*/images.json")) if read_json(p).get("state") == "queued"), None)
                if images:
                    with self.lock:
                        self.active_paths.add(images.parent.parent)
                    try:
                        self._images(images)
                    finally:
                        with self.lock:
                            self.active_paths.discard(images.parent.parent)
                else:
                    self._compact_idle(jobs)
            except Exception:
                logging.getLogger(__name__).exception("Asteroid archive queue will retry")

    def _compact_idle(self, jobs):
        from .storage import compact
        # One bounded FITS per idle tick; observation work always has priority.
        with self.lock:
            if self.stopping.is_set() or self.observations_busy():
                return
            for job in jobs:
                if job.parent in self.active_paths or read_json(job)["state"] in {"queued", "running"}:
                    continue
                for path in job.parent.rglob("*.fits"):
                    if compact(path):
                        return

    def _run(self, path):
        try:
            self.checkpoint(path)
            with self.lock:
                self._update(path, state="running", message="Retrieving measured DECam positions")
            record = read_json(path / "job.json")
            if record.get("mode") == "images":
                from .pixels import run
                result = run(record["search"], path, lambda: self.checkpoint(path),
                             lambda message: self._update(path, message=message))
                self.checkpoint(path)
                atomic_json(path / "result.json", result)
                with self.lock:
                    if read_json(path / "job.json")["state"] != "cancelled":
                        self._update(path, state="ready", message=f"{len(result['tracks'])} candidates ready to inspect")
                return
            rows, provenance = query(field_query(record["dataset"]), path / "source")
            detections, labels, originals = normalize(rows)
            self.checkpoint(path)
            result = associate(detections)
            tracks = []
            by_id = {d["id"]: d for d in detections}
            for track in result.pop("tracks"):
                ids = track["detection_ids"]
                known = {labels[i] for i in ids if labels[i]}
                status = "catalog_match" if len(known) == 1 and all(labels[i] for i in ids) else "conflicting_labels" if len(known) > 1 else "unidentified"
                observations = [{**by_id[i], "date_utc": str(TimeUTC(by_id[i]["mjd_utc"])),
                    "exptime": float(originals[i]["exptime"]), "source_group": originals[i]["groupid"],
                    "catalog_id": labels[i], "expname": originals[i]["expname"]} for i in ids]
                tracks.append({**track, "id": digest(ids)[:20], "catalog_status": status,
                    "catalog_id": next(iter(known)) if status == "catalog_match" else None,
                    "observations": observations})
            # The default sequence opens on an explicitly cataloged reference
            # with five verified archive images. This affects presentation only:
            # labels never enter the matcher or change its returned tracks.
            reference = "D4710" if record["dataset"] == "DEC16A_20160503_8b7587f-VR-120357S" else None
            tracks.sort(key=lambda t: (not (reference and t["catalog_id"] == reference),
                                      t["catalog_status"] != "unidentified", t["id"]))
            atomic_json(path / "result.json", {**result, "tracks": tracks, "source": provenance,
                "source_url": SOURCE_URL, "created_at": now(), "method": "same-night-linear-v1",
                "observatory": {"mpc_code": "W84", "telescope": "Blanco / DECam"}, "time_scale": "UTC",
                "method_sha256": file_hash(Path(__file__).parent / "linker.py"),
                "scope": "Associations of preselected archive detections. Unidentified does not mean newly discovered. No orbit has been fitted."})
            self.checkpoint(path)
            with self.lock:
                if read_json(path / "job.json")["state"] != "cancelled":
                    self._update(path, state="ready", message=f"{len(tracks)} tracks ready to inspect")
        except Cancelled:
            if self.stopping.is_set() and read_json(path / "job.json")["state"] != "cancelled":
                self._update(path, state="queued", message="Waiting to resume")
        except Exception as exc:
            message = str(exc) if isinstance(exc, (ArchiveError, ValueError)) else "Archive analysis failed; retry this saved sequence"
            failures = read_json(path / "field-manifest.json", {}).get("failed_exposures", [])
            if failures and "Fewer than four" in message:
                reasons = {f["reason"] for f in failures}
                if reasons == {"The complete field is not covered by the image and aligned quality mask"}:
                    message = "This field crosses an image edge. Shift the coordinates or choose another field; the failed exposures are included in Export."
            with self.lock:
                if read_json(path / "job.json")["state"] != "cancelled":
                    self._update(path, state="failed", message=message)

    def _images(self, state_path):
        path, track_id = state_path.parent.parent, state_path.parent.name
        try:
            self.checkpoint(path)
            atomic_json(state_path, {"state": "loading", "message": "Checking and aligning original exposures"})
            track = next(t for t in read_json(path / "result.json")["tracks"] if t["id"] == track_id)
            prepare_images(track["observations"], state_path.parent, lambda: self.checkpoint(path))
        except Cancelled:
            atomic_json(state_path, {"state": "queued" if self.stopping.is_set() else "unavailable", "version": IMAGE_VERSION, "message": "Image retrieval interrupted"})
        except Exception as exc:
            atomic_json(state_path, {"state": "unavailable", "version": IMAGE_VERSION, "message": str(exc) if isinstance(exc, ArchiveError) else "Images could not be verified; retry image retrieval"})


def TimeUTC(mjd):
    from astropy.time import Time
    return Time(mjd, format="mjd", scale="utc").isot + "Z"
