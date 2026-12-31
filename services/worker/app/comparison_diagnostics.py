"""fixed aperture raw checks for screening"""
import hashlib
import json
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, RLock

import numpy as np

from .color_camera import read_identification_image, color_review
from .comparison_stars import measure_star, saturation_limit, tracking_identity
from .executions import check_cancelled, ReductionCancelled
from .image_analysis import image_too_large
from .star_reference import inside_image

VERSION = 5
_YY, _XX = np.mgrid[-21:22, -21:22]
_RADIUS = np.hypot(_XX, _YY)
_SKY = (_RADIUS >= 14) & (_RADIUS <= 21)
_CORE = _RADIUS <= 5
for _geometry in (_YY, _XX, _RADIUS, _SKY, _CORE):
    _geometry.flags.writeable = False

SINGLE_COMPARISON_WARNING = "Select at least two comparison stars to measure relative scatter."


def cache_key(identity):
    return hashlib.sha256(json.dumps([VERSION, identity], sort_keys=True).encode()).hexdigest()


def subset_result(saved, identity, frames):
    """reuse aperture measurements, recompute ratios"""
    original = saved.get("request", {})
    if not isinstance(original, dict):
        return None
    #tracking may verify the selected stars
    variable = {"excluded_frames"} if identity.get("rise_tracking") else {"comparisons", "excluded_frames"}
    if not any(identity.get(key) for key in ("rise_tracking", "ioo_tracking", "soi_tracking")):
        variable.add("target")
    if {key: value for key, value in original.items() if key not in variable} != {
        key: value for key, value in identity.items() if key not in variable
    } or not set(original["excluded_frames"]).issubset(identity["excluded_frames"]):
        return None
    try:
        indices = [original["comparisons"].index(pixel) for pixel in identity["comparisons"]]
    except (KeyError, ValueError):
        return None
    result = {**saved, "request": identity}
    if saved.get("state") == "succeeded":
        try:
            by_file = {point["file"]: point for point in saved["points"]}
            if len(by_file) != len(saved["points"]):
                return None
            #require full coverage, keep review order
            points = []
            for frame in frames:
                point = by_file[frame["path"]]
                points.append({**point, "stars": [point["stars"][index] for index in indices]})
            result.update(points=points, stars=summarize(points, len(indices)),
                          completed_frames=len(points), total_frames=len(points),
                          alignment_failures=sum(any(star.get("error", "").startswith("Field tracking unavailable:")
                                                     for star in point["stars"]) for point in points),
                          aperture_radii=[saved["aperture_radii"][index] for index in indices])
            result["screening"] = selection_screening(points, identity["comparisons"])
        except (KeyError, IndexError, TypeError, ValueError):
            return None
        result["warnings"] = [warning for warning in saved.get("warnings", []) if warning != SINGLE_COMPARISON_WARNING]
        if len(indices) < 2:
            result["warnings"].append(SINGLE_COMPARISON_WARNING)
    return result


def selection_screening(points, comparisons):
    from .comparison_screening import screen_candidates
    candidates = [{"label": f"C{index + 1}", "pixel": list(pixel)} for index, pixel in enumerate(comparisons)]
    retained, removed, warnings = screen_candidates(candidates, {"points": points})
    return {"retained": [star["pixel"] for star in retained], "removed": removed, "warnings": warnings}


def aperture_measurement(data, position, radius, saturation=None):
    x, y = position
    ix, iy = int(round(x)), int(round(y))
    if not (22 <= ix < data.shape[1] - 22 and 22 <= iy < data.shape[0] - 22):
        raise ValueError("Outside the measurable image area")
    patch = np.asarray(data[iy-21:iy+22, ix-21:ix+22], dtype=float)
    yy, xx = _YY, _XX
    sky = patch[_SKY & np.isfinite(patch)]
    if len(sky) < 50:
        raise ValueError("Insufficient finite sky pixels")
    background = float(np.median(sky))
    noise = max(float(1.4826 * np.median(np.abs(sky-background))), .01)
    signal = patch - background
    weights = np.where(_CORE & np.isfinite(signal) & (signal > 3*noise), signal, 0.)
    if weights.sum() <= 0:
        raise ValueError("No detectable star near the tracked position")
    dx, dy = float((xx*weights).sum()/weights.sum()), float((yy*weights).sum()/weights.sum())
    if np.hypot(dx, dy) > 3:
        raise ValueError("Centroid displaced from the tracked position")
    aperture = np.hypot(xx-dx, yy-dy) <= radius
    if not np.isfinite(signal[aperture]).all():
        raise ValueError("Nonfinite pixels in the aperture")
    flux = float(signal[aperture].sum())
    if flux <= 0:
        raise ValueError("Nonpositive background-subtracted flux")
    sx = float((weights*(xx-dx)**2).sum()/weights.sum())
    sy = float((weights*(yy-dy)**2).sum()/weights.sum())
    fwhm = 2.355 * (math.sqrt(max(sx, 0)) + math.sqrt(max(sy, 0))) / 2
    peak = float(np.nanmax(patch[_CORE]))
    return {"flux": flux, "fwhm": fwhm, "x": ix+dx, "y": iy+dy,
            "snr": flux/math.sqrt(flux+int(aperture.sum())*noise**2),
            "saturated": bool(peak >= saturation) if saturation is not None else None}


def summarize(points, count):
    summaries = []
    normalized = np.full((len(points), count), np.nan)
    for index in range(count):
        fluxes = np.array([point["stars"][index].get("flux", np.nan) if point["stars"][index].get("saturated") is not True else np.nan for point in points])
        valid = np.isfinite(fluxes) & (fluxes > 0)
        if valid.any():
            normalized[valid, index] = fluxes[valid] / np.median(fluxes[valid])
    for index in range(count):
        ratios = np.full(len(points), np.nan)
        others = [other for other in range(count) if other != index]
        #need one measured comparison per frame
        if others:
            available = normalized[:, others]
            valid = np.isfinite(normalized[:, index]) & np.isfinite(available).any(axis=1)
            if valid.any():
                #empty rows stay unavailable
                ratios[valid] = normalized[valid, index] / np.nanmedian(available[valid], axis=1)
            finite = np.isfinite(ratios)
            if finite.any():
                ratios[finite] /= np.median(ratios[finite])
        values = ratios[np.isfinite(ratios)]
        samples = [point["stars"][index] for point in points]
        measured = [sample for sample in samples if "flux" in sample]
        summaries.append({"label": f"C{index+1}", "measured_frames": len(measured), "total_frames": len(points),
                          "relative_frames": len(values),
                          "relative_scatter_percent": float(100*1.4826*np.median(np.abs(values-np.median(values)))) if len(values) >= 5 else None,
                          "median_fwhm": float(np.median([sample["fwhm"] for sample in measured])) if measured else None,
                          "median_snr": float(np.median([sample["snr"] for sample in measured])) if measured else None,
                          "saturated_frames": sum(sample.get("saturated") is True for sample in measured),
                          "unknown_saturation_frames": sum(sample.get("saturated") is None for sample in measured),
                          "relative_flux": [float(value) if np.isfinite(value) else None for value in ratios]})
    return summaries


SPREAD_FRAMES = 100


def spread_frames(frames, limit=SPREAD_FRAMES):
    """even spread across night, ends included"""
    if len(frames) <= limit:
        return list(frames)
    step = (len(frames) - 1) / (limit - 1)
    return [frames[round(index * step)] for index in range(limit)]


def diagnose(dataset, request, frames, event, progress):
    from .alignment_reference import ReferenceAlignment
    from .alignment_sources import retain_diagnostics
    from . import ioo_registration, soi_registration
    from .liverpool_metadata import is_rise
    from .rise_registration import registration
    reference, reference_header = read_identification_image(dataset / request.reference_file)
    if reference.ndim != 2 or image_too_large(reference.shape[1], reference.shape[0], header=reference_header):
        raise ValueError("Comparison diagnostics support images up to 16.8 million pixels")
    radii = []
    for pixel in request.comparisons:
        try:
            radii.append(min(10., max(3., 1.5*measure_star(reference, *pixel)["fwhm"])))
        except ValueError:
            radii.append(5.)
    points = []
    alignment_failures = 0
    ioo = reference.shape == ioo_registration.SHAPE and ioo_registration.eligible(reference_header)
    soi = reference.shape == soi_registration.SHAPE and soi_registration.eligible(reference_header)
    if ioo or soi:
        reference = np.array(reference, order="C", copy=True)
        reference.flags.writeable = False
    alignment = None
    rise_reference = None
    for frame in frames:
        check_cancelled(event)
        measurements = []
        recovery = None
        try:
            if frame["path"] == request.reference_file:
                data, header = reference, reference_header
            else:
                data, header = read_identification_image(dataset / frame["path"])
            if data.shape != reference.shape or image_too_large(data.shape[1], data.shape[0], header=header):
                raise ValueError("Frame geometry differs from the reference")
            if frame["path"] == request.reference_file:
                coordinates = np.asarray(request.comparisons, dtype=float)
            else:
                try:
                    reliable = ioo_registration.registration(reference, data, reference_header, header, request.target) if ioo else None
                    if soi:
                        reliable = soi_registration.mosaic_registration(reference, data, reference_header, header,
                                                                        request.target, request.comparisons)
                    if reliable is not None:
                        transform, recovery = reliable
                    else:
                        if alignment is None:
                            alignment = ReferenceAlignment(reference, retain_sources=retain_diagnostics(dataset))
                        match = alignment.find(data)
                        if soi:
                            match = soi_registration.checked_alignment(match, reference, data, reference_header, header)
                        transform, _ = match
                except Exception:
                    check_cancelled(event)
                    if reference.shape != (513, 513) or not is_rise(reference_header) or not is_rise(header):
                        raise
                    if rise_reference is None:
                        #cache detections only on private pixels
                        rise_reference = np.array(reference, dtype=float, order="C", copy=True)
                        rise_reference.flags.writeable = False
                    recovered = registration(rise_reference, data, reference_header, header,
                                             request.target, request.comparisons)
                    if recovered is None:
                        raise
                    transform, recovery = recovered
                coordinates = transform(np.asarray(request.comparisons, dtype=float))
            limit = saturation_limit(header)
            for pixel, radius in zip(coordinates, radii):
                if not inside_image(pixel, data.shape[1], data.shape[0]):
                    measurements.append({"error": "Outside the image", "outside_frame": True})
                    continue
                try:
                    measurements.append(aperture_measurement(data, pixel, radius, limit))
                except ValueError as exc:
                    measurements.append({"error": str(exc)})
        except Exception as exc:
            check_cancelled(event)
            alignment_failures += 1
            measurements = [{"error": f"Field tracking unavailable: {type(exc).__name__}"} for _ in radii]
        points.append({"file": frame["path"], "observed_at": frame.get("observed_at"), "stars": measurements,
                       **({"registration": recovery} if recovery is not None else {})})
        progress(len(points), len(frames))
    return {"stars": summarize(points, len(radii)), "points": points, "aperture_radii": radii,
            "screening": selection_screening(points, request.comparisons),
            "alignment_failures": alignment_failures,
            "warnings": ["Diagnostics use fixed apertures on uploaded pixels, without applying new calibration. Reduction uses separately calibrated copies.",
                         "Relative scatter compares each star with the other comparisons. It includes tracking, seeing and detector effects; it is not proof of stellar variability.",
                         *([SINGLE_COMPARISON_WARNING] if len(radii) < 2 else [])]}


class DiagnosticsManager:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="comparison-diagnostics")
        self.lock = RLock()
        self.tasks = {}

    def context(self, dataset, request):
        review = color_review(dataset, json.loads((dataset.parent / "observation-review.json").read_text()))
        from .reference_context import reference_context
        context = reference_context(dataset, request.reference_file, request.revision, review=review)
        excluded = set(request.excluded_frames)
        if not excluded.issubset(context["files"]) or request.reference_file in excluded:
            raise ValueError("Choose a retained reference and valid exclusions")
        reference = next(frame for frame in review["frames"] if frame["path"] == request.reference_file)
        if any(x >= reference["width"] or y >= reference["height"] for x, y in [request.target, *request.comparisons]):
            raise ValueError("Selected star coordinates are outside the reference image")
        frames = [frame for frame in review["frames"] if frame["path"] not in excluded and not frame["error"]]
        if not frames:
            raise ValueError("No retained readable frames")
        if request.spread_frames:
            frames = spread_frames(frames)
        identity = request.model_dump(mode="json")
        identity.update(tracking_identity(dataset, request.reference_file, reference["width"], reference["height"]))
        identity["excluded_frames"] = sorted(excluded)
        #keep keys from saved measurements
        if not request.spread_frames:
            identity.pop("spread_frames")
        key = cache_key(identity)
        return dataset.parent / f"plate-solve-diagnostics-{key}.json", frames, identity

    def status(self, dataset, request):
        path, frames, identity = self.context(dataset, request)
        with self.lock:
            try:
                saved = json.loads(path.read_text())
            except (OSError, ValueError):
                saved = self.reuse_measurements(path, identity, frames)
                if saved is None:
                    return {"state": "idle", "request": identity}
                return saved
            if saved["state"] in {"queued", "solving"} and path not in self.tasks:
                saved.update(state="failed", message="Diagnostics interrupted. Run the check again.")
                self.write(path, saved)
        return saved

    def reuse_measurements(self, path, identity, frames):
        pending = None
        for candidate in sorted(path.parent.glob("plate-solve-diagnostics-*.json")):
            try:
                saved = json.loads(candidate.read_text())
                #old algorithm caches are incompatible
                if candidate.name != f"plate-solve-diagnostics-{cache_key(saved['request'])}.json":
                    continue
                if saved["state"] != "succeeded" and not (saved["state"] in {"queued", "solving"} and candidate in self.tasks):
                    continue
                result = subset_result(saved, identity, frames)
                if result is not None:
                    if result["state"] == "succeeded":
                        #skip extra checkpoint after exclusion edits
                        if saved["request"]["excluded_frames"] == identity["excluded_frames"]:
                            self.write(path, result)
                        return result
                    pending = pending or result
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return pending

    @staticmethod
    def write(path, payload):
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, allow_nan=False))
        temporary.replace(path)

    def start(self, dataset, request):
        path, frames, identity = self.context(dataset, request)
        with self.lock:
            current = self.status(dataset, request)
            if current["state"] in {"queued", "solving", "succeeded"}:
                return current
            if len(self.tasks) >= 2 or any(task.parent == path.parent for task in self.tasks):
                raise ValueError("Another comparison check is running. Wait for it to finish.")
            event = Event()
            self.tasks[path] = event
            payload = {"state": "queued", "request": identity, "completed_frames": 0, "total_frames": len(frames), "message": "Waiting to check selected comparisons…"}
            self.write(path, payload)
            self.pool.submit(self.run, dataset, request, frames, path, payload, event)
            return dict(payload)

    def run(self, dataset, request, frames, path, payload, event):
        try:
            def progress(done, total):
                with self.lock:
                    check_cancelled(event)
                    payload.update(state="solving", completed_frames=done, message=f"Checking frame {done} of {total}…")
                    self.write(path, payload)
            progress(0, len(frames))
            result = diagnose(dataset, request, frames, event, progress)
            check_cancelled(event)
            payload.update(result, state="succeeded", message="Comparison diagnostics complete. Review coverage and relative scatter.")
        except ReductionCancelled:
            payload.update(state="cancelled", message="Comparison check cancelled")
        except Exception as exc:
            payload.update(state="failed", message=str(exc))
        finally:
            with self.lock:
                if not event.is_set() and path.parent.exists():
                    self.write(path, payload)
                self.tasks.pop(path, None)

    def cancel_all(self, dataset):
        with self.lock:
            for path, event in self.tasks.items():
                if path.parent == dataset.parent:
                    event.set()
                    if path.exists():
                        payload = json.loads(path.read_text())
                        payload.update(state="cancelled", message="Comparison check cancelled")
                        self.write(path, payload)


diagnostics = DiagnosticsManager()
