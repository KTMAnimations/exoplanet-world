"""Background preparation for frame review using the reduction's CCDProc pixels."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, RLock

from .calibration import CalibrationSession, read_image
from .frame_checks import frame_warning, image_statistics
from .sequence_screening import VERSION as SCREENING_VERSION, measure_background, measure_background_pixels, screen_sequence

VERSION = 2


def preview_view(report):
    return "calibrated" if report.get("applied") or report.get("existing_calibration") else "uploaded"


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
        temporary.write_text(json.dumps(payload, allow_nan=False))
        temporary.replace(path)

    def identity(self, session, revision):
        # Calibration changes must invalidate screening even if science metadata
        # hasn't changed. Uploads are immutable; each new session verifies bytes.
        sources = [(file.relative_to(session.dataset).as_posix(), session.digest(file)) for file in session.files]
        return hashlib.sha256(json.dumps([VERSION, SCREENING_VERSION, revision, sources]).encode()).hexdigest()

    def status(self, dataset, revision):
        with self.lock:
            try:
                saved = json.loads(self.path(dataset).read_text())
            except (OSError, ValueError):
                return {"state": "idle", "revision": revision, "completed": 0, "total": 0, "frames": {}}
            if saved.get("revision") != revision or saved.get("version") != VERSION or saved.get("screening_version") != SCREENING_VERSION:
                return {"state": "idle", "revision": revision, "completed": 0, "total": 0, "frames": {}}
            if saved["state"] == "succeeded":
                for frame in saved.get("frames", {}).values():
                    if frame.get("view") != "calibrated" or frame.get("calibration_error"):
                        continue
                    key = frame.get("calibration", {}).get("cache_key", "")
                    if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
                        return {"state": "idle", "revision": revision, "completed": 0, "total": 0, "frames": {}}
                    cache = dataset.parent / "preview-calibration" / key
                    if not (cache / "report.json").is_file() or (not frame["calibration"].get("on_demand") and not frame["calibration"].get("unchanged_pixels") and not (cache / "reference.fits").is_file()):
                        return {**saved, "state": "idle", "completed": 0}
            if saved["state"] in {"queued", "preparing"} and self.path(dataset) not in self.tasks:
                saved.update(state="failed", interrupted=True, message="Frame preparation was interrupted. Retry to resume from cached images.")
                self.write(self.path(dataset), saved)
            return saved

    def start(self, dataset, review, revision, retry=False):
        path = self.path(dataset)
        session = CalibrationSession(dataset)
        stamp = [(file.relative_to(dataset).as_posix(), file.stat().st_size, file.stat().st_mtime_ns)
                 for file in [*session.files, *(dataset / frame["path"] for frame in review["frames"])]]
        stamp = hashlib.sha256(json.dumps(stamp).encode()).hexdigest()
        with self.lock:
            current = self.status(dataset, revision)
            if current["state"] in {"queued", "preparing"} or current.get("stamp") == stamp and (current["state"] == "succeeded" or current["state"] == "failed" and not retry and not current.get("interrupted")):
                return current
            payload = {"version": VERSION, "screening_version": SCREENING_VERSION, "revision": revision,
                       "stamp": stamp,
                       "state": "queued", "message": "Preparing calibrated frames…", "completed": 0,
                       "total": len(review["frames"]), "frames": {}}
            self.write(path, payload)
            # Hold the lock through task registration so a fast worker cannot
            # finish before its Future is recorded.
            cancelled = Event()
            self.cancelled[path] = cancelled
            self.tasks[path] = self.pool.submit(self.run, dataset, review, session, payload, cancelled)
            return payload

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

    def run(self, dataset, review, session, payload, cancelled, *, max_frames=None):
        path = self.path(dataset)
        try:
            payload = {**payload, "frames": dict(payload.get("frames", {})) if max_frames else {},
                       "identity": self.identity(session, payload["revision"]), "state": "preparing"}
            measurements = dict(payload.get("_measurements", {})) if max_frames else {}
            processed = 0
            for index, frame in enumerate(review["frames"]):
                if max_frames and frame["path"] in payload["frames"]:
                    continue
                if cancelled.is_set():
                    return
                info = {"view": "uploaded", "warning": frame.get("warning"), "uploaded_warning": frame.get("warning")}
                if frame.get("error"):
                    info["error"] = frame["error"]
                    measurements[frame["path"]] = {"unavailable": frame["error"]}
                else:
                    try:
                        file, report = session.prepare({"reference_file": frame["path"], "revision": payload["revision"]})
                        pixels = None
                        if report.get("on_demand"):
                            pixels, header = read_image(file, calibrated=True)
                            from .color_camera import identification_pixels
                            display_pixels = identification_pixels(pixels, header)
                            statistics = image_statistics(display_pixels)
                            warning = statistics["warning"]
                            from .preview import warm_lco_preview
                            try:
                                warm_lco_preview(file, dataset.parent / "preview-calibration", display_pixels, header, statistics)
                            except (OSError, ValueError):
                                pass  # A disposable preview must not stop scientific checks.
                            del display_pixels
                        else:
                            warning = frame_warning(file)
                        info.update(view=preview_view(report), calibration=report, warning=warning)
                        try:
                            measured = measure_background_pixels(pixels, header) if pixels is not None else measure_background(file)
                        except (OSError, ValueError, TypeError) as exc:
                            measurements[frame["path"]] = {"unavailable": str(exc)}
                            measured = None
                        # Do not mix uncorrected pixels with corrected images,
                        # or different sets of calibration steps in one baseline.
                        basis = [report.get("applied", []), report.get("existing_steps", []), bool(report.get("approximate"))]
                        if measured is not None:
                            measured["group"] = json.dumps([measured["group"], basis])
                            measured["pixel_basis"] = info["view"]
                            measurements[frame["path"]] = measured
                    except (OSError, ValueError, TypeError) as exc:
                        info.update(calibration_error=str(exc), warning=f"Calibration unavailable: {exc}")
                        measurements[frame["path"]] = {"unavailable": str(exc)}
                if not frame.get("error"):
                    pixels = None  # Retain measurements, never a sequence of image arrays.
                payload["frames"][frame["path"]] = info
                if cancelled.is_set():
                    return
                payload.update(completed=index + 1, message=f"Preparing frames {index + 1} / {payload['total']}…")
                if max_frames:
                    payload["_measurements"] = measurements
                with self.lock:
                    self.write(path, payload)
                processed += 1
                if max_frames and processed >= max_frames and len(payload["frames"]) < len(review["frames"]):
                    return
            payload.pop("_measurements", None)
            screened = screen_sequence(measurements)
            for name, info in payload["frames"].items():
                info["screening"] = screened[name]
            payload.update(state="succeeded", message="Frame calibration and background checks complete.")
            with self.lock:
                self.write(path, payload)
        except Exception as exc:
            payload.update(state="failed", message=f"Could not prepare frames: {exc}")
            with self.lock:
                self.write(path, payload)
        finally:
            with self.lock:
                self.tasks.pop(path, None)
                self.cancelled.pop(path, None)

    def enrich(self, review, status):
        return {**review, "frame_preparation": status,
                "frames": [{**frame, **status.get("frames", {}).get(frame["path"], {})} for frame in review["frames"]]}


frame_preparation = FramePreparation()
