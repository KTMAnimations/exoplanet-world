#!/usr/bin/env python3
"""Benchmark the real, offline worker plate solvers on unchanged FITS pixels.

No image or catalog coordinates are uploaded. Install the worker's Astropy/NumPy
dependencies and configure EXOPLANET_WORLD_ASTAP_* / EXOPLANET_WORLD_ASTROMETRY_* first.

Example:
  python scripts/benchmark-plate-solving.py frame1.fits frame2.fits \
      --repeats 3 --output /tmp/plate-benchmark.json

For reference solutions or source provenance, --manifest accepts a JSON list:
  [{"path": "frame.fits", "hdu": 0, "source_url": "https://...",
    "reference_wcs": "independent.wcs", "reference_hdu": 0,
    "hints": {"center_ra": 31.3, "center_dec": 46.8, "radius": 2}}]
Relative paths in a manifest are resolved against the manifest's directory.
Without reference_wcs, an existing celestial WCS in the input is the reference.
An approximate pointing header is never treated as a reference WCS.

Exit status: 0 passed; 1 regression/coordinate gate failed; 2 incomplete evidence
(missing solver, reference, or successful baseline); 130 interrupted. Synthetic
unit tests of this script are not evidence of real solver speed or accuracy.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import io
import json
import platform
import re
import statistics
import sys
import tempfile
import time
import warnings
from datetime import datetime, timezone
from pathlib import Path
from threading import Event

import astropy
import astropy.units as u
import numpy as np
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.wcs import WCS
from astropy.wcs.utils import proj_plane_pixel_scales

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "worker"))


def celestial_wcs(header):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        candidate = WCS(header).celestial
    return candidate if candidate.has_celestial else None


def metadata_hints(header, width, height):
    """Mirror the worker's loose metadata constraints; never reuse its answer."""
    hints = {}
    reference = celestial_wcs(header)
    if reference is not None:
        scale = np.asarray(proj_plane_pixel_scales(reference)) * 3600
        center = reference.pixel_to_world((width - 1) / 2, (height - 1) / 2).icrs
        if np.isfinite(scale).all() and (scale > 0).all() and (scale < 1000).all():
            hints.update(scale_units="arcsecperpix", scale_type="ul",
                         scale_lower=float(scale.min() * .75), scale_upper=float(scale.max() * 1.25))
        if np.isfinite([center.ra.deg, center.dec.deg]).all():
            hints.update(center_ra=float(center.ra.deg), center_dec=float(center.dec.deg), radius=2.)
    if "scale_units" not in hints:
        for key in ("IM_SCALE", "PIXSCALE", "SECPIX"):
            try:
                scale = float(header.get(key, 0))
                if np.isfinite(scale) and 0 < scale < 1000:
                    hints.update(scale_units="arcsecperpix", scale_type="ev", scale_est=scale, scale_err=25)
                    break
            except (TypeError, ValueError):
                continue
    if "center_ra" not in hints:
        for ra_key, dec_key in (("OBJCTRA", "OBJCTDEC"), ("RA", "DEC")):
            try:
                ra, dec = header[ra_key], header[dec_key]
                ra_unit = u.hourangle if isinstance(ra, str) and re.search(r"[:h\s]", ra.strip()) else u.deg
                center = SkyCoord(ra, dec, unit=(ra_unit, u.deg), frame="icrs")
                if np.isfinite([center.ra.deg, center.dec.deg]).all():
                    hints.update(center_ra=float(center.ra.deg), center_dec=float(center.dec.deg), radius=2.)
                    break
            except (KeyError, TypeError, ValueError):
                continue
    scale_max = hints.get("scale_upper", hints.get("scale_est", 0) * 1.25)
    if scale_max and "center_ra" in hints:
        hints["radius"] = float(max(2., min(180., np.hypot(width, height) * scale_max / 7200 + 1.)))
    return hints


def load_frame(item):
    with fits.open(item["path"], memmap=False) as hdus:
        hdu = hdus[item.get("hdu", 0)]
        data, header = np.asarray(hdu.data), hdu.header.copy()
        if data.ndim != 2 or min(data.shape) < 2:
            raise ValueError("Choose a two-dimensional image HDU; debayer color data before benchmarking.")
        if not np.isfinite(data).any():
            raise ValueError("Image contains no finite pixels.")
        height, width = data.shape
        content = io.BytesIO()
        # Match the application: strip all metadata and keep original geometry.
        fits.PrimaryHDU(data=data.astype(np.float32)).writeto(content)
    hints = metadata_hints(header, width, height)
    hints.update(item.get("hints", {}))
    reference_header = fits.getheader(item["reference_wcs"], item.get("reference_hdu", 0)) \
        if item.get("reference_wcs") else header
    reference = celestial_wcs(reference_header)
    return content.getvalue(), width, height, hints, reference


def coordinate_error(solution, reference, width, height, grid_size=7):
    """Compare independent WCS across the field, including SIP distortion.

    Pixel error maps reference sky positions back through the solved WCS.
    This measures agreement with the supplied reference, not absolute catalog
    truth; a stale or approximate reference can itself be wrong.
    """
    x, y = np.meshgrid(np.linspace(0, width - 1, grid_size),
                       np.linspace(0, height - 1, grid_size))
    reference_sky = reference.pixel_to_world(x.ravel(), y.ravel())
    solved_sky = solution.pixel_to_world(x.ravel(), y.ravel())
    solved_x, solved_y = solution.world_to_pixel(reference_sky)
    pixel_error = np.hypot(solved_x - x.ravel(), solved_y - y.ravel())
    sky_error = reference_sky.separation(solved_sky).arcsec
    if not np.isfinite(pixel_error).all() or not np.isfinite(sky_error).all():
        raise ValueError("Nonfinite coordinates in the solution/reference comparison.")
    return {"grid_points": int(pixel_error.size),
            "pixel_rms": float(np.sqrt(np.mean(pixel_error ** 2))),
            "pixel_p95": float(np.percentile(pixel_error, 95)),
            "pixel_max": float(pixel_error.max()),
            "sky_rms_arcsec": float(np.sqrt(np.mean(sky_error ** 2))),
            "sky_max_arcsec": float(sky_error.max())}


def failure_state(exc):
    if isinstance(exc, InterruptedError):
        return "cancelled"
    if isinstance(exc, TimeoutError) or re.search(r"time.?out|did not finish|time limit|within .*minute", str(exc), re.I):
        return "timeout"
    if re.search(r"unavailable|not installed|not configured|could not start", str(exc), re.I):
        return "unavailable"
    return "unsolved"


def run_solver(name, adapters, content, work_root, width, height, hints, astap_seconds, local_seconds,
               minimum_astap_height=None):
    started = time.monotonic()
    attempts, solution = [], None
    order = ("astap", "local") if name == "auto" else (name,)
    if minimum_astap_height is None:
        minimum_astap_height = getattr(adapters.get("astap"), "MIN_AUTO_HEIGHT", 960)
    if name == "auto" and height < minimum_astap_height and adapters.get("local") is not None \
            and adapters["local"].configuration() is not None:
        attempts.append({"solver": "astap", "state": "skipped", "seconds": 0.,
                         "reason": f"Image height is below {minimum_astap_height}; ASTAP's small-image warning would be rejected."})
        order = ("local",)
    for solver in order:
        adapter = adapters.get(solver)
        attempt_start = time.monotonic()
        last_log = ""
        def progress(log):
            nonlocal last_log
            last_log = log
        if adapter is None or adapter.configuration() is None:
            attempts.append({"solver": solver, "state": "unavailable", "seconds": 0.})
            continue
        try:
            timeout = astap_seconds if solver == "astap" else local_seconds
            output = adapter.solve(content, work_root, width, height, hints, Event(), progress,
                                   timeout_seconds=timeout)
            with fits.open(io.BytesIO(output)) as hdus:
                solution = celestial_wcs(hdus[0].header)
            if solution is None:
                raise ValueError("Solver returned no celestial WCS.")
            attempts.append({"solver": solver, "state": "succeeded", "seconds": time.monotonic() - attempt_start})
            break
        except (ValueError, OSError, InterruptedError) as exc:
            state = failure_state(exc)
            attempts.append({"solver": solver, "state": state, "seconds": time.monotonic() - attempt_start,
                             "error": str(exc)[:1000]})
            if state == "cancelled":
                break
        finally:
            if attempts and attempts[-1]["solver"] == solver:
                found = re.findall(r"(?:found\s+(\d+)\s+(?:sources|stars)|(\d+)\s+stars,)", last_log, re.I)
                if found:
                    attempts[-1]["detected_sources"] = int(next(value for value in found[-1] if value))
    state = "succeeded" if solution is not None else next(
        (value for value in ("cancelled", "timeout", "unsolved", "unavailable")
         if any(attempt["state"] == value for attempt in attempts)), "unavailable")
    return {"solver": name, "state": state, "seconds": time.monotonic() - started,
            "used_solver": attempts[-1]["solver"] if state == "succeeded" else None,
            "attempts": attempts, "_wcs": solution}


def evaluate_gate(frames, max_pixel_error, allow_no_reference=False):
    failures, incomplete, relative_failures, reference_failures = [], [], [], []
    if not frames:
        incomplete.append("No frames were benchmarked.")
    for frame in frames:
        label = frame["name"]
        baseline = [r for r in frame["runs"] if r["solver"] == "local"]
        candidates = [r for r in frame["runs"] if r["solver"] == "auto"]
        if not baseline or not candidates:
            incomplete.append(f"{label}: both local baseline and auto chain are required.")
            continue
        if any(run["state"] == "unavailable" for run in baseline):
            incomplete.append(f"{label}: local Astrometry.net is unavailable.")
        if any(a["solver"] == "astap" and a["state"] == "unavailable"
               for r in candidates for a in r["attempts"]):
            incomplete.append(f"{label}: ASTAP is unavailable; the candidate did not exercise the new solver.")
        baseline_solved = any(run["state"] == "succeeded" for run in baseline)
        if baseline_solved and any(run["state"] != "succeeded" for run in candidates):
            relative_failures.append(f"{label}: automatic chain failed a frame the local baseline solved.")
        if not baseline_solved:
            incomplete.append(f"{label}: no successful baseline solution.")
        if not frame["has_reference_wcs"] and not allow_no_reference:
            incomplete.append(f"{label}: no independent reference WCS (agreement alone is insufficient).")
        for run in candidates:
            if run["state"] == "succeeded" and baseline_solved:
                agreement = run.get("local_agreement")
                if agreement is None or agreement["pixel_max"] > max_pixel_error:
                    relative_failures.append(f"{label}: automatic solution disagrees with the local baseline by more than {max_pixel_error:g} pixels.")
            if run["state"] == "succeeded" and frame["has_reference_wcs"]:
                error = run.get("reference_error")
                if error is None or error["pixel_max"] > max_pixel_error:
                    reference_failures.append(f"{label}: automatic solution exceeds {max_pixel_error:g} pixel reference limit.")
    failures.extend(relative_failures + reference_failures)
    relative_incomplete = [reason for reason in incomplete if "independent reference WCS" not in reason]
    reference_incomplete = any(not frame["has_reference_wcs"] for frame in frames) or not frames
    return {"status": "failed" if failures else "incomplete" if incomplete else "passed",
            "max_reference_pixel_error": max_pixel_error, "failures": list(dict.fromkeys(failures)),
            "incomplete": list(dict.fromkeys(incomplete)), "allow_no_reference": allow_no_reference,
            "relative_regression_status": "failed" if relative_failures else "incomplete" if relative_incomplete else "passed",
            "absolute_reference_status": "failed" if reference_failures else "incomplete" if reference_incomplete else "passed"}


def summarize(frames):
    result = {}
    for name in ("local", "astap", "auto"):
        runs = [r for f in frames for r in f["runs"] if r["solver"] == name]
        successful = [r["seconds"] for r in runs if r["state"] == "succeeded"]
        result[name] = {"runs": len(runs), "succeeded": len(successful),
                        "states": {s: sum(r["state"] == s for r in runs) for s in
                                   ("succeeded", "unsolved", "timeout", "cancelled", "unavailable")},
                        "success_p50_seconds": statistics.median(successful) if successful else None,
                        "success_p95_seconds": float(np.percentile(successful, 95)) if successful else None,
                        "all_runs_p95_seconds": float(np.percentile([r["seconds"] for r in runs], 95)) if runs else None}
    baseline, auto = result["local"]["success_p50_seconds"], result["auto"]["success_p50_seconds"]
    result["auto_median_speedup_vs_local"] = baseline / auto if baseline and auto else None
    return result


def assess_speed(frames, max_p95_ratio=1.):
    """Do not disguise a slow/failed candidate by timing only successful runs."""
    comparisons = []
    for frame in frames:
        baseline = [run for run in frame["runs"] if run["solver"] == "local"]
        candidate = [run for run in frame["runs"] if run["solver"] == "auto"]
        result = {"name": frame["name"], "status": "incomplete"}
        if baseline and candidate and all(run["state"] == "succeeded" for run in baseline + candidate):
            local = np.array([run["seconds"] for run in baseline])
            auto = np.array([run["seconds"] for run in candidate])
            result.update(local_median_seconds=float(np.median(local)), auto_median_seconds=float(np.median(auto)),
                          local_p95_seconds=float(np.percentile(local, 95)), auto_p95_seconds=float(np.percentile(auto, 95)),
                          median_ratio_auto_over_local=float(np.median(auto) / np.median(local)),
                          p95_ratio_auto_over_local=float(np.percentile(auto, 95) / np.percentile(local, 95)))
            result["status"] = "passed" if result["p95_ratio_auto_over_local"] <= max_p95_ratio else "failed"
        comparisons.append(result)
    states = [frame["status"] for frame in comparisons]
    return {"status": "failed" if "failed" in states else "incomplete" if not states or "incomplete" in states else "passed",
            "max_per_frame_p95_ratio_auto_over_local": max_p95_ratio, "frames": comparisons,
            "public_service_baseline": "unmeasured: no image uploads or public queue timing were performed",
            "interpretation": "Descriptive small-sample timing gate; not a statistical confidence test or production ARM64 latency guarantee."}


def reference_comparisons(frames):
    """Keep local/reference and candidate/reference errors visible together."""
    comparisons = []
    for frame in frames:
        if not frame["has_reference_wcs"]:
            continue
        result = {"name": frame["name"], "status": "incomplete"}
        baseline = [r["reference_error"] for r in frame["runs"] if r["solver"] == "local" and "reference_error" in r]
        auto = [r["reference_error"] for r in frame["runs"] if r["solver"] == "auto" and "reference_error" in r]
        if baseline and auto:
            for label, errors in (("local", baseline), ("auto", auto)):
                result[f"{label}_reference_pixel_rms"] = max(error["pixel_rms"] for error in errors)
                result[f"{label}_reference_pixel_max"] = max(error["pixel_max"] for error in errors)
            result["reference_rms_increase_pixels"] = result["auto_reference_pixel_rms"] - result["local_reference_pixel_rms"]
            result["reference_max_increase_pixels"] = result["auto_reference_pixel_max"] - result["local_reference_pixel_max"]
            # A 1e-6 pixel epsilon permits numerical noise, not a larger scientific error budget.
            result["status"] = "no_observed_reference_error_increase" if \
                max(result["reference_rms_increase_pixels"], result["reference_max_increase_pixels"]) <= 1e-6 \
                else "reference_error_increased"
        comparisons.append(result)
    return comparisons


def solver_fingerprints(adapters):
    """Record the exact binaries/index subset without copying catalog data."""
    fingerprints = {}
    for name, adapter in adapters.items():
        config = adapter.configuration()
        if config is None:
            fingerprints[name] = {"available": False}
            continue
        executable, catalog = config
        patterns = ("*.1476", "*.290") if name == "astap" else ("index-*.fits",)
        paths = sorted({path for pattern in patterns for path in catalog.glob(pattern) if path.is_file()})
        def digest(path):
            value = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    value.update(chunk)
            return value.hexdigest()
        fingerprints[name] = {"available": True, "executable": executable.name,
                              "executable_sha256": digest(executable),
                              "adapter_sha256": digest(Path(adapter.__file__)),
                              "catalog_file_count": len(paths),
                              "catalog_files": [{"name": path.name, "bytes": path.stat().st_size,
                                                 "sha256": digest(path)} for path in paths]}
    return fingerprints


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("images", nargs="*", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--astap-timeout", type=float, default=30.)
    parser.add_argument("--local-timeout", type=float, default=300.)
    parser.add_argument("--minimum-astap-height", type=int,
                        help="Default matches app.astap.MIN_AUTO_HEIGHT; set 0 to benchmark pre-optimization behavior.")
    parser.add_argument("--max-p95-ratio", type=float, default=1.,
                        help="Speed gate: maximum per-frame auto/local p95 ratio (default: no regression).")
    parser.add_argument("--max-pixel-error", type=float, default=2.)
    parser.add_argument("--grid-size", type=int, default=7)
    parser.add_argument("--allow-no-reference", action="store_true",
                        help="Permit success-only gating for unreferenced frames; never claims absolute accuracy.")
    args = parser.parse_args(argv)
    if args.repeats < 1 or args.grid_size < 2 or min(args.astap_timeout, args.local_timeout, args.max_pixel_error, args.max_p95_ratio) <= 0 \
            or (args.minimum_astap_height is not None and args.minimum_astap_height < 0):
        parser.error("Repeats/grid size must be positive (grid >=2), and limits must be greater than zero.")
    items = [{"path": str(path.resolve())} for path in args.images]
    if args.manifest:
        manifest = json.loads(args.manifest.read_text())
        if not isinstance(manifest, list):
            parser.error("Manifest must contain a JSON list.")
        for entry in manifest:
            item = dict(entry)
            for key in ("path", "reference_wcs"):
                if item.get(key):
                    item[key] = str((args.manifest.parent / item[key]).resolve())
            items.append(item)
    if not items:
        parser.error("Supply at least one FITS image or manifest entry.")
    adapters = {}
    for name, module in (("astap", "app.astap"), ("local", "app.local_astrometry")):
        try:
            adapters[name] = importlib.import_module(module)
        except ImportError as exc:
            print(f"{module} unavailable: {exc}", file=sys.stderr)
    if args.minimum_astap_height is None:
        args.minimum_astap_height = getattr(adapters.get("astap"), "MIN_AUTO_HEIGHT", 960)
    frames = []
    with tempfile.TemporaryDirectory(prefix="exoplanet-world-plate-benchmark-") as temporary:
        for item in items:
            content, width, height, hints, reference = load_frame(item)
            frame = {"name": Path(item["path"]).name, "path": item["path"],
                     "source_url": item.get("source_url"), "input_sha256": hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest(),
                     "pixel_fits_sha256": hashlib.sha256(content).hexdigest(), "width": width, "height": height,
                     "hints": hints, "has_reference_wcs": reference is not None,
                     "reference_source": item.get("reference_wcs", "input header") if reference is not None else None,
                     "reference_has_sip": bool(reference is not None and reference.sip is not None), "runs": []}
            solutions = {}
            for repeat in range(args.repeats):
                # Rotate order to reduce systematic OS cache/order bias. No artificial cache flush.
                order = ("local", "astap", "auto")
                order = order[repeat % 3:] + order[:repeat % 3]
                for name in order:
                    started = time.monotonic()
                    pixels, w, h, current_hints, _ = load_frame(item)
                    run = run_solver(name, adapters, pixels, Path(temporary), w, h, current_hints,
                                     args.astap_timeout, args.local_timeout, args.minimum_astap_height)
                    run["seconds"] = time.monotonic() - started
                    solution = run.pop("_wcs")
                    run["repeat"] = repeat + 1
                    if solution is not None:
                        run["solution_has_sip"] = solution.sip is not None
                        if reference is not None:
                            try:
                                run["reference_error"] = coordinate_error(solution, reference, w, h, args.grid_size)
                            except Exception as exc:
                                run["reference_error_message"] = str(exc)
                        solutions[(repeat, name)] = solution
                    frame["runs"].append(run)
                    print(f"{frame['name']} {name} #{repeat+1}: {run['state']} in {run['seconds']:.3f}s", flush=True)
                for run in frame["runs"]:
                    key = (repeat, run["solver"])
                    if run["repeat"] == repeat + 1 and key in solutions and (repeat, "local") in solutions:
                        try:
                            run["local_agreement"] = coordinate_error(solutions[key], solutions[(repeat, "local")],
                                                                      width, height, args.grid_size)
                        except Exception as exc:
                            run["local_agreement_error"] = str(exc)
            frames.append(frame)
    gate = evaluate_gate(frames, args.max_pixel_error, args.allow_no_reference)
    report = {"schema_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
              "host": {"system": platform.system(), "machine": platform.machine(), "processor": platform.processor(),
                       "python": platform.python_version(), "astropy": astropy.__version__, "numpy": np.__version__},
              "method": {"offline": True, "repeats": args.repeats, "grid_size": args.grid_size,
                         "astap_timeout_seconds": args.astap_timeout, "local_timeout_seconds": args.local_timeout,
                         "minimum_astap_height": args.minimum_astap_height,
                         "timing": "Includes FITS read, metadata extraction, float32 header-stripped serialization, process startup, source extraction, matching, and WCS parsing. Excludes dependency/catalog download and report generation.",
                         "cache": "Normal OS cache; order rotates. Not a controlled cold-cache benchmark.",
                         "accuracy": "WCS agreement with supplied/input reference; no independent catalog crossmatch. Solver agreement is reported separately and is not absolute accuracy."},
              "solver_dependencies": solver_fingerprints(adapters),
              "summary": summarize(frames), "gate": gate, "speed_gate": assess_speed(frames, args.max_p95_ratio),
              "reference_comparisons": reference_comparisons(frames),
              "referenced_frames_gate": evaluate_gate([frame for frame in frames if frame["has_reference_wcs"]],
                                                        args.max_pixel_error), "frames": frames}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(json.dumps({"summary": report["summary"], "gate": gate, "speed_gate": report["speed_gate"]}, indent=2))
    return 1 if "failed" in (gate["status"], report["speed_gate"]["status"]) else \
        2 if "incomplete" in (gate["status"], report["speed_gate"]["status"]) else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
