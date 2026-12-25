"""Background preparation for frame review using the reduction's CCDProc pixels."""
import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from threading import Event, RLock

from .calibration import CalibrationSession, read_image
from .frame_checks import FRAME_CHECKS_VERSION, frame_warning, image_statistics
from .image_analysis import ImageAnalysis
from .sequence_screening import VERSION as SCREENING_VERSION, measure_background, measure_background_pixels, screen_sequence

# 4: LCO frames whose BANZAI astrometry failed are flagged.
VERSION = 4
BATCH_FRAMES = 8


@lru_cache(maxsize=2)
def _read_preparation(path, identity):
    # Frame navigation and status polling share a multi-megabyte checkpoint
    # on long nights. Atomic writes change its identity; retain only two reads.
    saved = json.loads(path.read_text())
    if (not isinstance(saved, dict) or not isinstance(saved.get("state"), str)
            or saved["state"] not in {"queued", "preparing", "succeeded", "failed"}
            or not isinstance(saved.get("frames"), dict)
            or any(not isinstance(frame, dict) for frame in saved["frames"].values())):
        raise ValueError("Invalid frame preparation checkpoint")
    return saved


def preview_view(report):
    return "calibrated" if report.get("applied") or report.get("existing_calibration") else "uploaded"


ASTROMETRY_FAILED = "LCO's astrometry failed for this frame."


def lco_astrometry_warning(path):
    """BANZAI records a failed astrometric fit as a nonzero WCSERR and leaves the pointing WCS in place.

    EXOTIC places the target from each frame's own WCS, so such a frame points it at the wrong pixels."""
    from astropy.io import fits
    from .lco_pixels import is_banzai
    try:
        with fits.open(path, memmap=False) as hdus:
            header = hdus["SCI"].header if "SCI" in hdus else hdus[0].header
            if not is_banzai(header):
                return None
            return None if str(header.get("WCSERR", 0)).strip() in {"0", "0.0"} else ASTROMETRY_FAILED
    except (OSError, ValueError, KeyError, IndexError):
        return None


class FramePreparation:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="frame-preparation")
        self.lock = RLock()
        self.tasks = {}
        self.cancelled = {}

    @staticmethod
    def path(dataset):
        return dataset.resolve().parent / "frame-preparation.json"

    @staticmethod
    def write(path, payload):
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, allow_nan=False, separators=(",", ":")))
        temporary.replace(path)

    def identity(self, session, revision):
        # Calibration changes must invalidate screening even if science metadata
        # hasn't changed. Uploads are immutable; each new session verifies bytes.
        sources = [(file.relative_to(session.dataset).as_posix(), session.digest(file)) for file in session.files]
        from .science_protocol import calibration_runtime
        return hashlib.sha256(json.dumps([VERSION, SCREENING_VERSION, FRAME_CHECKS_VERSION,
                                          calibration_runtime(), revision, sources], sort_keys=True).encode()).hexdigest()

    @staticmethod
    def public(payload):
        return {key: value for key, value in payload.items() if not key.startswith("_")}

    def status(self, dataset, revision, *, reference_file=None):
        return self.public(self._status(dataset, revision, reference_file=reference_file))

    @staticmethod
    def frame_cached(dataset, frame):
        if frame.get("view") != "calibrated" or frame.get("calibration_error"):
            return True
        report = frame.get("calibration", {})
        key = report.get("cache_key", "")
        if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            return False
        # These checks measured immutable originals, not generated FITS pixels.
        # Evicting their disposable preview/report does not invalidate the
        # measurements; the selected preview regenerates and verifies its report.
        if report.get("on_demand") or report.get("unchanged_pixels"):
            return True
        cache = dataset.parent / "preview-calibration" / key
        return (cache / "report.json").is_file() and (cache / "reference.fits").is_file()

    def _status(self, dataset, revision, *, reference_file=None):
        with self.lock:
            try:
                path = self.path(dataset)
                stat = path.stat()
                saved = _read_preparation(path, (stat.st_dev, stat.st_ino, stat.st_size,
                                                 stat.st_mtime_ns, stat.st_ctime_ns))
            except (OSError, ValueError):
                return {"state": "idle", "revision": revision, "completed": 0, "total": 0, "frames": {}}
            if saved.get("revision") != revision or saved.get("version") != VERSION or saved.get("screening_version") != SCREENING_VERSION:
                return {"state": "idle", "revision": revision, "completed": 0, "total": 0, "frames": {}}
            if saved["state"] == "succeeded":
                # Navigation needs only the selected frame's cache. Full review,
                # progress and reduction admission continue checking every frame.
                frames = saved.get("frames", {})
                selected = frames.values() if reference_file is None else (frames.get(reference_file),)
                for frame in selected:
                    if frame is not None and not self.frame_cached(dataset, frame):
                        return {**saved, "state": "idle", "completed": 0}
            if saved["state"] in {"queued", "preparing"} and self.path(dataset) not in self.tasks:
                saved = {**saved, "state": "failed", "interrupted": True,
                         "message": "Frame preparation was interrupted. Retry to resume from cached images."}
                self.write(self.path(dataset), saved)
            return saved

    def start(self, dataset, review, revision, retry=False):
        path = self.path(dataset)
        session = CalibrationSession(dataset)
        stamp, checkpoint_sources = [], []
        for file in [*session.files, *(dataset / frame["path"] for frame in review["frames"])]:
            stat = file.stat()
            source = (file.relative_to(dataset).as_posix(), stat.st_size, stat.st_mtime_ns)
            stamp.append(source)
            checkpoint_sources.append((*source, stat.st_ctime_ns, stat.st_ino))
        stamp = hashlib.sha256(json.dumps(stamp).encode()).hexdigest()
        checkpoint_stamp = hashlib.sha256(json.dumps(checkpoint_sources).encode()).hexdigest()
        with self.lock:
            current = self._status(dataset, revision)
            if current["state"] in {"queued", "preparing"} or current.get("stamp") == stamp and (current["state"] == "succeeded" or current["state"] == "failed" and not retry and not current.get("interrupted")):
                return self.public(current)
            resumable = (current.get("stamp") == stamp and current.get("_checkpoint_stamp") == checkpoint_stamp
                         and isinstance(current.get("_measurements"), dict))
            frames = current.get("frames", {}) if resumable else {}
            measurements = current.get("_measurements", {}) if resumable else {}
            payload = {"version": VERSION, "screening_version": SCREENING_VERSION, "revision": revision,
                       "stamp": stamp, "_checkpoint_stamp": checkpoint_stamp, "identity": current.get("identity") if resumable else None,
                       "state": "queued", "message": "Preparing calibrated frames…", "completed": len(frames),
                       "total": len(review["frames"]), "frames": frames, "_measurements": measurements}
            self.write(path, payload)
            # Hold the lock through task registration so a fast worker cannot
            # finish before its Future is recorded.
            cancelled = Event()
            self.cancelled[path] = cancelled
            self.tasks[path] = self.pool.submit(self._run_batch, dataset, review, session, payload, cancelled)
            return self.public(payload)

    def _run_batch(self, dataset, review, session, payload, cancelled, identity=None):
        path = self.path(dataset)
        try:
            # The immutable session's calibration hashes are checked once, not
            # again for every turn through the shared queue.
            identity = identity or self.identity(session, payload["revision"])
            payload = self.run(dataset, review, session, payload, cancelled, max_frames=BATCH_FRAMES, identity=identity)
            with self.lock:
                if not cancelled.is_set() and payload["state"] == "preparing":
                    if len(self.tasks) > 1:
                        # Waiting observations retain metadata, not full-sized
                        # calibration arrays while another dataset takes a turn.
                        session.read.cache_clear()
                    self.tasks[path] = self.pool.submit(self._run_batch, dataset, review, session, payload, cancelled, identity)
                    return
        except Exception:
            logging.getLogger(__name__).warning("Frame preparation paused for %s", path.parent.name, exc_info=True)
            payload.update(state="failed", interrupted=True, message="Frame preparation paused. Retry to resume completed checks.")
            with self.lock:
                self.write(path, payload)
        finally:
            with self.lock:
                # A rescheduled batch owns this entry until its final turn.
                if cancelled.is_set() or payload["state"] != "preparing":
                    session.read.cache_clear()
                    self.tasks.pop(path, None)
                    self.cancelled.pop(path, None)

    def cancel(self, dataset):
        path = self.path(dataset)
        with self.lock:
            future = self.tasks.get(path)
            if future is None:
                return
            self.cancelled[path].set()
            if future.cancel():
                self.tasks.pop(path, None)
                self.cancelled.pop(path, None)
                return
        # Wait before deleting an upload so in-flight cache writes cannot
        # recreate its directories after the owned data has been removed.
        future.result()

    @staticmethod
    def measure(frame, session, revision, *, overview=None, playback=True):
        """One independent frame; sequence screening runs only after collection.

        With playback off, `overview` stays empty. The checks read the same
        pixels; the playback image is made when a viewer first asks for it.
        """
        info = {"view": "uploaded", "warning": frame.get("warning"), "uploaded_warning": frame.get("warning")}
        if frame.get("error"):
            return {**info, "error": frame["error"]}, {"unavailable": frame["error"]}
        try:
            reference = {"reference_file": frame["path"], "revision": revision}
            decoded = []
            file, report = session.prepare(reference, decoded=decoded) if overview is not None else session.prepare(reference)
            pixels = None
            if report.get("on_demand") or (overview is not None and report.get("applied")):
                # The same masked or calibrated pixels supply the warning,
                # playback image and background measurement.
                pixels, header = decoded.pop() if decoded else read_image(file, calibrated=True)
                from .color_camera import identification_pixels
                from .preview import _pixel_preview, warm_lco_preview
                display_pixels = identification_pixels(pixels, header)
                analysis = ImageAnalysis(display_pixels)
                statistics = image_statistics(display_pixels, analysis=analysis)
                warning = statistics["warning"]
                try:
                    if overview is None:
                        warm_lco_preview(file, session.dataset.parent / "preview-calibration", display_pixels, header, statistics, analysis=analysis)
                    elif playback:
                        overview.update(_pixel_preview(display_pixels, header, max_size=512, statistics=statistics,
                                                       analysis=analysis, lossless_full=True))
                except (OSError, ValueError):
                    pass  # A disposable preview must not stop scientific checks.
                del display_pixels, analysis
            else:
                # Warnings for unchanged pixels use the original FITS dtype.
                warning = frame_warning(file)
                if overview is not None:
                    from .color_camera import identification_pixels
                    from .preview import _pixel_preview
                    try:
                        pixels, header = read_image(file, calibrated=True)
                        if playback:
                            overview.update(_pixel_preview(identification_pixels(pixels, header), header, max_size=512,
                                                           lossless_full=True))
                    except (OSError, ValueError, TypeError):
                        pass
            info.update(view=preview_view(report), calibration=report, warning=warning or lco_astrometry_warning(session.dataset / frame["path"]))
            try:
                measured = measure_background_pixels(pixels, header) if pixels is not None else measure_background(file)
            except (OSError, ValueError, TypeError) as exc:
                measured = {"unavailable": str(exc)}
            if "unavailable" not in measured:
                # Never mix different calibration steps in the sequence baseline.
                basis = [report.get("applied", []), report.get("existing_steps", []), bool(report.get("approximate"))]
                measured["group"] = json.dumps([measured["group"], basis])
                measured["pixel_basis"] = info["view"]
            return info, measured
        except (OSError, ValueError, TypeError) as exc:
            return {**info, "calibration_error": str(exc), "warning": f"Calibration unavailable: {exc}"}, {"unavailable": str(exc)}

    def run(self, dataset, review, session, payload, cancelled, *, max_frames=None, identity=None):
        path = self.path(dataset)
        try:
            identity = identity or self.identity(session, payload["revision"])
            measurements = payload.get("_measurements", {}) if payload.get("identity") == identity else {}
            frames = {frame["path"]: payload.get("frames", {})[frame["path"]] for frame in review["frames"]
                      if frame["path"] in measurements and frame["path"] in payload.get("frames", {})
                      and self.frame_cached(dataset, payload["frames"][frame["path"]])}
            measurements = {name: measurements[name] for name in frames}
            payload = {**payload, "frames": frames, "_measurements": measurements,
                       "completed": len(frames), "identity": identity, "state": "preparing"}
            processed = 0
            for index, frame in enumerate(review["frames"]):
                if frame["path"] in payload["frames"]:
                    continue
                if cancelled.is_set():
                    return payload
                info, measurements[frame["path"]] = self.measure(frame, session, payload["revision"])
                payload["frames"][frame["path"]] = info
                if cancelled.is_set():
                    return payload
                payload.update(completed=len(payload["frames"]), message=f"Preparing frames {len(payload['frames'])} / {payload['total']}…")
                with self.lock:
                    self.write(path, payload)
                processed += 1
                if max_frames and processed >= max_frames and len(payload["frames"]) < len(review["frames"]):
                    return payload
            payload.pop("_measurements", None)
            screened = screen_sequence(measurements)
            for name, info in payload["frames"].items():
                info["screening"] = screened[name]
            payload.update(state="succeeded", message="Frame calibration and background checks complete.")
            with self.lock:
                self.write(path, payload)
            return payload
        except Exception as exc:
            payload.update(state="failed", message=f"Could not prepare frames: {exc}")
            with self.lock:
                self.write(path, payload)
            return payload

    def enrich(self, review, status):
        return {**review, "frame_preparation": status,
                "frames": [{**frame, **status.get("frames", {}).get(frame["path"], {})} for frame in review["frames"]]}


frame_preparation = FramePreparation()
