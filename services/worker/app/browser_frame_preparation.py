"""collect frame checks in owning interpreter"""
import hashlib
import gzip
import json
from pathlib import Path
import re
import stat
import sys
import uuid
import zlib
from tempfile import TemporaryDirectory

from app.calibration import CalibrationSession, _open_banzai
from app.frame_preparation import FramePreparation, VERSION
from app.reference_context import review_revision
from app.sequence_screening import RISE_VERSION, VERSION as SCREENING_VERSION, current_screening, screen_sequence, stale_rise_measurement
from app.image_preview_cache import MAX_BYTES, preview_cache_path, read_preview, save_preview
from app.science_protocol import calibration_runtime

contexts = {}


def read_json(path, default=None):
    return json.loads(path.read_text()) if path.is_file() else default


def preview_path(root, index, revision, *, review=None):
    if review is None:
        review = read_json(root / "observation-review.json")
    source = root / "dataset" / review["frames"][index]["path"]
    identity = hashlib.sha256(json.dumps([revision, VERSION, SCREENING_VERSION, calibration_runtime()], sort_keys=True).encode()).hexdigest()
    return preview_cache_path(root / "previews" / "prepared" / identity, source, True, 512)


def _read_cache(path):
    with gzip.open(path, "rb") as source:
        data = source.read(MAX_BYTES + 1)
    return json.loads(data) if len(data) <= MAX_BYTES else None


def cached_preview(root, index, revision):
    try:
        saved = _read_cache(preview_path(root, index, revision))
        if isinstance(saved, str) and re.fullmatch(r"[0-9a-f]{64}\.json\.gz", saved):
            saved = read_preview(root / "preview-calibration" / "display" / saved)
        if (isinstance(saved, dict) and saved.get("index") == index
                and saved.get("frame_review_revision") == revision
                and all(key in saved for key in ("file", "width", "height", "pixels", "calibration", "histogram", "auto_limits"))):
            return saved
    except (OSError, ValueError, EOFError, zlib.error):
        pass
    return None


def archive_cache(root, runtime):
    return root / "previews" / "archive" / runtime


def read_archive_preview(file, *, playback=True):
    try:
        #checks may omit the playback image
        saved = read_preview(file) if playback else _read_cache(file)
    except (OSError, ValueError, EOFError, zlib.error):
        return None
    if not isinstance(saved, dict) or not isinstance(saved.get("info"), dict) or not isinstance(saved.get("measurement"), dict):
        return None
    if stale_rise_measurement(saved["measurement"]):
        return None
    if saved.get("resolution") != "preview" and saved.get("checks_only") is not True:
        return None
    report = saved["info"].get("calibration")
    if (not isinstance(report, dict) or not report.get("existing_calibration") or report.get("applied")
            or not (report.get("on_demand") or report.get("unchanged_pixels"))
            or not re.fullmatch(r"[a-f0-9]{64}", str(report.get("cache_key")))):
        return None
    return saved


def warm_archive_frame(root, runtime, path, checksum, source, *, playback=True, alignment=False):
    from app.archive_providers import PROVIDERS, filename_pattern
    from app.browser_lco_inputs import SHA256
    name = Path(path).name
    #only calibrated frames measured before full sequence
    if (path != f"science/{name}" or not SHA256.fullmatch(checksum) or not SHA256.fullmatch(runtime)
            or not any(filename_pattern(provider).fullmatch(name) for provider, spec in PROVIDERS.items() if spec["calibrated"])):
        raise ValueError("Invalid archive frame identity")
    destination = archive_cache(root, runtime) / f"{name}.gz"
    if destination.exists():
        saved = read_archive_preview(destination, playback=playback)
        if saved and saved["info"]["calibration"].get("source_sha256") == checksum:
            return True
    #work outside dataset until manifest admitted
    with TemporaryDirectory() as staging:
        dataset = Path(staging) / "dataset"
        (dataset / "science").mkdir(parents=True)
        (dataset / path).symlink_to(source)
        with _open_banzai(dataset / path) as current:
            session = CalibrationSession(dataset, banzai=current)
            overview = {}
            try:
                if session.files:
                    return False
                from app.alignment_sources import offer_frame
                observe = (lambda data: offer_frame((root, runtime), data)) if alignment else None
                info, measurement = FramePreparation.measure({"path": path}, session, checksum, overview=overview,
                                                             playback=playback, observe=observe)
            finally:
                session.read.cache_clear()
        report = info.get("calibration", {})
        if ((playback and not overview) or not report.get("existing_calibration") or report.get("source_sha256") != checksum
                or not (report.get("on_demand") or report.get("unchanged_pixels"))):
            return False
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not playback:
            overview["checks_only"] = True
        save_preview(destination, {**overview, "info": info, "measurement": measurement})
        return destination.is_file()


def _checkpoint_version(path):
    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_ino:
            return (info.st_ino, info.st_size, info.st_mtime_ns)
    except (OSError, MemoryError, OverflowError):
        pass
    return None


class _DiskCheckpoint:
    """append rows within a browser filesystem savepoint"""
    def __init__(self, atomic):
        self.atomic = atomic
        self.version = None
        self.capacity = 0

    def write(self, path, control, rows, additions):
        prefix = control[:-1] + b',"frames":{'
        frames, samples = rows["frames"], rows["_measurements"]
        if len(prefix) > 1024 or len(frames) > 16 * 1024**2:
            self.version = None
            return False
        #json whitespace keeps both offsets stable
        prefix = prefix.ljust(1024)
        if (self.version and additions and len(frames) <= self.capacity
                and _checkpoint_version(path) == self.version):
            changes = ((0, prefix),
                       (len(prefix) + len(frames) - len(additions["frames"]), additions["frames"] + b'}'),
                       (self.version[1] - 2, additions["_measurements"] + b'}}'))

            def append():
                with path.open("r+b", buffering=0) as stream:
                    for position, data in changes:
                        stream.seek(position)
                        if stream.write(data) != len(data):
                            raise OSError("Could not save the frame checks")
                return True

            if self.atomic(str(path), self.version[0], append):
                self.version = _checkpoint_version(path)
                return True

        #grow occasionally through atomic file replacement
        padding = 128 * 1024
        capacity = len(frames) + padding
        temporary = path.with_suffix(".tmp")
        try:
            snapshot = b"".join((prefix, frames, b'}', b' ' * padding, b',"_measurements":{', samples, b'}}'))
        except MemoryError:
            self.version = None
            return False
        if temporary.write_bytes(snapshot) != len(snapshot):
            raise OSError("Could not save the frame checks")
        temporary.replace(path)
        self.capacity = capacity
        self.version = _checkpoint_version(path)
        return True


def _disk_checkpoint(total):
    if sys.platform == "emscripten" and total >= 256:
        try:
            from pyodide_js import FS
            atomic = getattr(FS, "updateFrameCheckpoint", None)
            if callable(atomic):
                return _DiskCheckpoint(atomic)
        except (ImportError, AttributeError):
            pass
    return None


class Preparation:
    def __init__(self, root, revision, runtime=None):
        self.root = root
        self.dataset = root / "dataset"
        self.review = read_json(root / "observation-review.json")
        if revision != review_revision(self.review):
            raise ValueError("The observation changed. Reload its review.")
        self.revision = revision
        self.session = CalibrationSession(self.dataset)
        self.warmed = {}
        if runtime and re.fullmatch("[0-9a-f]{64}", runtime) and not self.session.files:
            from app.archive_providers import calibrated_dataset
            if calibrated_dataset(self.dataset):
                self.warmed = {"science/" + file.name[:-3]: file for file in archive_cache(root, runtime).glob("*.gz")}
        manager = FramePreparation()
        try:
            identity = manager.identity(self.session, revision)
        finally:
            manager.pool.shutdown(wait=False)
        saved = read_json(FramePreparation.path(self.dataset), {})
        compatible = (saved.get("revision") == revision and saved.get("version") == VERSION
                      and current_screening(saved) and saved.get("identity") == identity)
        completed = compatible and saved.get("state") == "succeeded"
        measurements = saved.get("_measurements", {}) if compatible else {}
        frames = {frame["path"]: saved["frames"][frame["path"]] for frame in self.review["frames"]
                  if compatible and frame["path"] in saved.get("frames", {})
                  and (completed or frame["path"] in measurements)
                  and FramePreparation.frame_cached(self.dataset, saved["frames"][frame["path"]])}
        if completed and len(frames) != len(self.review["frames"]):
            #finished checkpoints drop raw background samples
            frames = {}
            completed = False
        self.payload = {"version": VERSION, "screening_version": SCREENING_VERSION, "revision": revision,
                        "identity": identity, "frames": frames, "completed": len(frames),
                        "total": len(self.review["frames"]), "state": "preparing",
                        #first frame waits for night masters
                        "message": ("Combining calibration frames…" if not frames and self.session.files
                                    else f"Preparing frames {len(frames)} / {len(self.review['frames'])}…"),
                        "_measurements": {name: measurements[name] for name in frames if name in measurements}}
        if completed and len(frames) == len(self.review["frames"]):
            self.payload = saved
        self.token = str(uuid.uuid4())
        self.source_hashes = {}
        self.encoded = None
        self.disk_checkpoint = _disk_checkpoint(self.payload["total"])

    def status(self):
        status = FramePreparation.public(self.payload)
        #skip speculative solves before sequence screening
        if self.review["frames"] and status["state"] == "preparing":
            first = self.review["frames"][0]["path"]
            measurement = self.payload["_measurements"].get(first)
            if isinstance(measurement, dict) and measurement.get("rise_screening") == RISE_VERSION and measurement.get("rise_warning"):
                status["first_rise_failed"] = True
        return status

    def plan(self):
        return {"token": self.token, "revision": self.revision, "identity": self.payload["identity"],
                "review": self.review, "status": self.status(),
                "calibrations": [{"path": file.relative_to(self.dataset).as_posix(), "bytes": file.stat().st_size}
                                 for file in self.session.files],
                "download_prepared": [i for i, frame in enumerate(self.review["frames"]) if frame["path"] in self.warmed],
                "remaining": [index for index, frame in enumerate(self.review["frames"])
                              if frame["path"] not in self.payload["frames"]]}

    def validate(self, request):
        if request.get("token") != self.token or request.get("revision") != self.revision:
            raise ValueError("Frame preparation changed. Reopen its review.")
        index = request.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(self.review["frames"]):
            raise ValueError("Invalid preparation frame")
        return self.review["frames"][index]

    def measure(self, index, playback=True):
        frame = self.review["frames"][index]
        overview = {}
        warmed = self.warmed.get(frame["path"])
        saved = read_archive_preview(warmed, playback=playback) if warmed and not frame.get("error") else None
        report = saved["info"]["calibration"] if saved else {}
        #identical inputs give identical measurement
        if (saved and report.get("reference_file") == frame["path"]
                and report.get("source_sha256") == self.session.digest(self.dataset / frame["path"])):
            info = saved.pop("info")
            info["uploaded_warning"] = frame.get("warning")
            report["frame_review_revision"] = self.revision
            measurement = saved.pop("measurement")
            if playback:
                overview = saved
        else:
            info, measurement = FramePreparation.measure(frame, self.session, self.revision, overview=overview, playback=playback)
        result = {"index": index, "token": self.token, "revision": self.revision,
                  "info": info, "measurement": measurement, "artifacts": []}
        if not frame.get("error") and not info.get("calibration_error"):
            report = info["calibration"]
            directory = self.root / "preview-calibration" / report["cache_key"]
            result["artifacts"] = [path.relative_to(self.root).as_posix()
                                   for name in ("reference.fits", "report.json")
                                   if (path := directory / name).is_file()]
            if overview:
                result["preview"] = {**overview, "file": frame["path"], "index": index, "frame_review_revision": self.revision,
                                     "calibration": report, "preview_view": info["view"]}
        return result

    def validate_result(self, request):
        frame = self.validate(request)
        info, measurement = request.get("info"), request.get("measurement")
        if not isinstance(info, dict) or not isinstance(measurement, dict):
            raise ValueError("Incomplete frame preparation result")
        artifacts = request.get("artifacts", [])
        report = info.get("calibration", {})
        key = report.get("cache_key", "")
        if artifacts and (not re.fullmatch("[a-f0-9]{64}", key)
                          or any(path not in {f"preview-calibration/{key}/reference.fits", f"preview-calibration/{key}/report.json"}
                                 for path in artifacts)):
            raise ValueError("Invalid prepared image cache")
        expected = self.source_hashes.get(request["index"])
        if expected and report and report.get("source_sha256") != expected:
            raise ValueError("Prepared pixels do not match the original frame")
        image = request.get("preview")
        if image is not None and (image.get("file") != frame["path"] or image.get("index") != request["index"]
                                  or image.get("frame_review_revision") != self.revision
                                  or image.get("calibration", {}).get("cache_key") != key):
            raise ValueError("Prepared preview belongs to another frame")
        return frame

    def checkpoint(self, name):
        """write the same complete atomic snapshot"""
        path = FramePreparation.path(self.dataset)
        payload = self.payload
        if payload["state"] != "preparing" or payload["total"] < 64:
            self.encoded = None
            FramePreparation.write(path, payload)
            return

        def encode(value):
            return json.dumps(value, allow_nan=False, separators=(",", ":")).encode("ascii")

        #completed rows stay immutable until screening
        fields = ("frames", "_measurements")
        additions = {}
        if self.encoded is None:
            self.encoded = {key: bytearray(encode(payload[key])[1:-1]) for key in fields}
        else:
            for key in fields:
                additions[key] = b"," + encode({name: payload[key][name]})[1:-1]
                self.encoded[key].extend(additions[key])
        control = encode({k: v for k, v in payload.items() if k not in fields})
        if self.disk_checkpoint and self.disk_checkpoint.write(path, control, self.encoded, additions):
            return
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(b"".join((control[:-1], b',"frames":{', self.encoded["frames"],
                                        b'},"_measurements":{', self.encoded["_measurements"], b'}}')))
        temporary.replace(path)

    def commit(self, request, *, incremental=False):
        frame = self.validate_result(request)
        if frame["path"] in self.payload["frames"]:
            return self.status()
        if not FramePreparation.frame_cached(self.dataset, request["info"]):
            raise ValueError("Prepared image cache is incomplete")
        if request.get("preview"):
            path = preview_path(self.root, request["index"], self.revision, review=self.review)
            try:
                report = request["info"]["calibration"]
                cache = self.root / "preview-calibration"
                pixels_file = (self.dataset / frame["path"] if report.get("on_demand") or report.get("unchanged_pixels")
                               else cache / report["cache_key"] / "reference.fits")
                display = preview_cache_path(cache, pixels_file, True, 512)
                #playback and metadata share one overview
                save_preview(display, request["preview"])
                if display.is_file():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    save_preview(path, display.name)
            except OSError:
                pass  #checks stay valid when display cache fills
        payload = self.payload
        previous = payload.copy()
        payload["frames"][frame["path"]] = request["info"]
        payload["_measurements"][frame["path"]] = request["measurement"]
        payload.update(completed=len(payload["frames"]),
                       message=f"Preparing frames {len(payload['frames'])} / {payload['total']}…")
        if payload["completed"] == payload["total"]:
            #collect in sequence order
            measurements = {frame["path"]: payload["_measurements"][frame["path"]]
                            for frame in self.review["frames"]}
            screened = screen_sequence(measurements)
            payload["frames"] = {frame["path"]: {**payload["frames"][frame["path"]], "screening": screened[frame["path"]]}
                                 for frame in self.review["frames"]}
            payload.pop("_measurements", None)
            payload.update(state="succeeded", message="Frame calibration and background checks complete.")
            self.session.release_images()
        try:
            self.checkpoint(frame["path"])
        except Exception:
            #resume only from the durable snapshot
            self.encoded = None
            previous["frames"].pop(frame["path"])
            previous["_measurements"].pop(frame["path"])
            self.payload = previous
            raise
        if warmed := self.warmed.pop(frame["path"], None):
            try:
                warmed.unlink(missing_ok=True)
            except OSError:
                pass
        status = self.status()
        if incremental and payload["state"] == "preparing":
            return {**status, "incremental": True, "frames": {frame["path"]: request["info"]}}
        return status


def start(root, revision, runtime=None):
    for context in contexts.values():
        context.session.release_images()
    contexts.clear()
    context = Preparation(root, revision, runtime)
    contexts[str(root)] = context
    return context.plan()


def context_for(root, request):
    context = contexts.get(str(root))
    if context is None:
        raise ValueError("Frame preparation was interrupted. Retry its review.")
    context.validate(request)
    return context


def source(root, request):
    context = context_for(root, request)
    frame = context.review["frames"][request["index"]]
    path = context.dataset / frame["path"]
    context.source_hashes[request["index"]] = context.session.digest(path)
    return path.relative_to(root).as_posix()
