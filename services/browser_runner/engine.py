"""json command boundary for one worker"""
from contextlib import contextmanager, redirect_stdout, redirect_stderr
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
from threading import Event
from time import monotonic
import zipfile

import numpy as np

ROOT = Path("/observations")
MAX_EXPANDED = 768 * 1024**2
disk_backed = False
emit_callback = lambda _message: None


def image_scale(root, reference_file=None):
    from app.inspector import _image_header
    from app.image_scale import image_scale as header_scale
    from app.reference_context import review_revision
    from app.execution_workspace import checked_wcs
    review = read_json(root / "observation-review.json", {})
    first = next((frame for frame in review.get("frames", []) if not frame.get("error")
                  and (not reference_file or frame["path"] == reference_file)), None)
    if not first:
        return None
    #use selected frame scale first
    value = header_scale(_image_header(root / "dataset" / first["path"]))
    if value is not None:
        return value
    #verified solve measures reference geometry
    for path in root.glob('browser-wcs-*.json'):
        try:
            saved = read_json(path, {})
            if (saved.get('reference_file') == first['path'] and saved.get('state') == 'succeeded'
                    and saved.get('frame_review_revision') == review_revision(review)):
                value = header_scale(checked_wcs(saved, first))
                if value is not None:
                    return value
        except (OSError, ValueError, KeyError, TypeError):
            continue  #stale solve cache cannot hide scale
    return None


def emit(**message):
    emit_callback(json.dumps(message, allow_nan=False))


def root_for(job_id):
    if not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9-]{36}", job_id):
        raise ValueError("Invalid browser observation")
    root = ROOT / job_id
    root.mkdir(parents=True, exist_ok=True)
    return root


def read_json(path, default=None):
    return json.loads(path.read_text()) if path.is_file() else default


def observation_review(root, *, change=None, check_gains=False):
    from app.exotic_fit_validation import MINIMUM_FIT_FRAMES
    from app.reference_context import review_revision
    from app.frame_exclusions import load_exclusions, normalize_exclusions, save_exclusions
    from app.inspector import calibration_review, refresh_review_settings
    from app.reduction_filters import standard_passbands
    from app.frame_preparation import VERSION as PREPARATION_VERSION
    from app.sequence_screening import current_screening
    review = read_json(root / "observation-review.json")
    if not review:
        raise ValueError("Inspect this observation first")
    review = refresh_review_settings(root / "dataset", review)
    if check_gains and not review.get("gain_groups"):
        from app.inspector import _gain_groups, _image_header
        #older inspections omitted gain groups
        dataset = (root / "dataset").resolve()
        headers = {}
        for frame in review["frames"]:
            path = (dataset / frame["path"]).resolve()
            if dataset not in path.parents or frame.get("error"):
                continue
            headers[frame["path"]] = _image_header(path)
        review = {**review, "gain_groups": _gain_groups(headers)}
    revision = review_revision(review)
    if change is not None:
        if change.get("revision") != revision:
            raise ValueError("The observation changed. Reload the review.")
        excluded = normalize_exclusions(review, change["excluded_frames"])
    else:
        excluded = load_exclusions(root, review, revision)
    skipped = set(excluded)
    kept = [frame for frame in review["frames"] if frame["path"] not in skipped]
    calibration = calibration_review(root / "dataset", kept)
    preparation = read_json(root / "frame-preparation.json")
    if (preparation and preparation.get("revision") == revision
            and preparation.get("version") == PREPARATION_VERSION
            and current_screening(preparation)):
        preparation = {key: value for key, value in preparation.items() if key != "_measurements"}
        review = {**review, "frame_preparation": preparation, "frames": [
            {**frame, **preparation.get("frames", {}).get(frame["path"], {})} for frame in review["frames"]]}
    if not review.get("frame_preparation"):
        review["frame_preparation"] = {"revision": revision, "state": "queued", "completed": 0,
            "total": len(review["frames"]), "frames": {}, "message": "Checking frames in the background…"}
    passbands = standard_passbands()
    if change is not None:
        #validate retained images before saving
        save_exclusions(root, review, revision, excluded)
    return {**review, "minimum_fit_frames": MINIMUM_FIT_FRAMES, "on_demand_calibration": True, "revision": revision, "excluded_frames": excluded, "filters": sorted(passbands),
            "filter_passbands": passbands, "calibration_review": calibration,
            "calibrations": {kind: count > 0 for kind, count in calibration["counts"].items()}}


def inspect(root, request):
    from app.models import ReductionRequest
    from app.runner import inspect_observation
    source = root / "source" / ("input.txt" if request.get("report") else "input.zip")
    from app.archive_providers import PROVIDERS, provider_for_root
    provider = provider_for_root(root)
    directory = bool(disk_backed and provider)
    if directory:
        source = root / 'dataset' / PROVIDERS[provider]['provenance']
    if not source.is_file():
        raise ValueError("Reopen the original observation file to continue")
    if source.suffix == ".zip":
        with zipfile.ZipFile(source) as archive:
            members = archive.infolist()
            expanded = sum(member.file_size for member in members)
            if len(members) > 10000:
                raise ValueError("Local reductions support ZIPs with up to 10,000 entries")
            if not disk_backed and expanded > MAX_EXPANDED:
                raise ValueError("This observation expands beyond the browser's 768 MiB limit. Select a smaller sequence.")
            if disk_backed:
                os.environ['EXOPLANET_WORLD_MAX_ARCHIVE_FILES'] = '10000'
                os.environ['EXOPLANET_WORLD_MAX_UNPACKED_BYTES'] = str(expanded)
    preserved = {name: (root / name).read_bytes() for name in ("observing-setup.json", "observation-review.json")
                 if request.get("restore") and (root / name).is_file()}
    #keep the zip shaped request boundary
    request_path = f'{root.name}/lco.zip' if directory else source.relative_to(ROOT).as_posix()
    metadata = inspect_observation(ReductionRequest(job_id=root.name, archive_path=request_path,
        observer_code=request["observerCode"], inspect_only=True),
        inspection_progress=lambda fraction, message: emit(progress=round(2 + fraction * 15), message=message))
    for name, data in preserved.items():
        (root / name).write_bytes(data)
    if source.suffix == ".zip" or directory:
        from app.image_analysis import image_too_large
        review = read_json(root / "observation-review.json")
        if any(image_too_large(frame["width"], frame["height"],
                               reference_file=frame.get("path") if directory and provider == "liverpool" else None)
               for frame in review["frames"]):
            raise ValueError("Browser reductions support images up to 16.8 million pixels")
        #sequence screening must not block review
    if directory:
        from app.browser_lco_inputs import directory_source
        checksum = directory_source(root, provider=provider)['source_sha256']
    else:
        from browser_storage import open_source
        with open_source(source) as file:
            checksum = hashlib.file_digest(file, "sha256").hexdigest()
    return {"metadata": metadata.model_dump(mode="json"), "sourceSha256": checksum,
            "pixelScale": image_scale(root) if source.suffix == ".zip" or directory else None}


def frame(root, request, calibrated=False, *, strict_calibration=False):
    from app.reference_context import reference_context
    from app.preview import frame_pixels, calibrated_selection_preview
    #skip full calibration inventory revalidation
    review = read_json(root / "observation-review.json")
    if not review:
        raise ValueError("Inspect this observation first")
    name = request.get("reference_file") or review["frames"][int(request.get("index", 0))]["path"]
    reference = reference_context(root / "dataset", name, request.get("revision"))
    size = 512 if request.get("resolution") == "preview" else None
    if calibrated and size and not strict_calibration:
        from app.browser_frame_preparation import cached_preview
        index = next(i for i, item in enumerate(review["frames"]) if item["path"] == name)
        saved = cached_preview(root, index, reference["revision"])
        if saved is not None:
            return saved
    from app.frame_preparation import preview_view
    if calibrated and strict_calibration:
        result = calibrated_selection_preview(root / "dataset", reference, max_size=size, lossless_full=True)
    elif calibrated:
        #review uses no op calibration policy
        from app.calibration import prepare_frame
        _, report = prepare_frame(root / "dataset", reference)
        if preview_view(report) == "calibrated":
            result = calibrated_selection_preview(root / "dataset", reference, prepared=report, max_size=size, lossless_full=True)
        else:
            result = frame_pixels(root / "dataset", reference, max_size=size, lossless_full=True)
            result["calibration"] = report
    else:
        result = frame_pixels(root / "dataset", reference, max_size=size, lossless_full=True)
    result["preview_view"] = preview_view(result["calibration"]) if calibrated else "uploaded"
    return result


def prepare_frames(root, *, incremental=False):
    from app.reference_context import review_revision
    from app.calibration import CalibrationSession
    from app.frame_preparation import FramePreparation, VERSION
    from app.sequence_screening import VERSION as SCREENING_VERSION, current_screening
    review = read_json(root / "observation-review.json")
    revision = review_revision(review)
    manager = FramePreparation()
    payload = {"version": VERSION, "screening_version": SCREENING_VERSION, "revision": revision,
        "state": "preparing", "completed": 0, "total": len(review["frames"]), "frames": {}}
    saved = read_json(root / "frame-preparation.json", {})
    if incremental and all(saved.get(key) == payload[key] for key in ("version", "revision")) and current_screening(saved):
        if saved.get("state") == "succeeded":
            return saved
        payload = saved
    original_write = manager.write
    def write(path, state):
        original_write(path, state)
        if not incremental:
            emit(progress=16 + round(2 * state["completed"] / max(1, state["total"])),
                 message=state.get("message", "Preparing calibrated frame review"))
    manager.write = write
    try:
        session = CalibrationSession(root / "dataset")
        cancelled = Event()
        deadline = monotonic() + 0.25
        #yield after one slow frame
        for _ in range(8 if incremental else 1):
            payload = manager.run(root / "dataset", review, session, payload, cancelled,
                                  max_frames=1 if incremental else None)
            if not incremental or payload["state"] != "preparing" or monotonic() >= deadline:
                break
        return {key: value for key, value in read_json(root / "frame-preparation.json").items() if key != "_measurements"}
    finally:
        manager.pool.shutdown(wait=False)


def chart(root, planet, *, display=False):
    from urllib.parse import urlencode
    from app.preview import reference_chart
    from app.catalog_targets import planet_host
    host = planet_host(planet)
    if not host:
        raise ValueError("Enter the full planet name")
    result = reference_chart(root / "dataset", host, planet)
    if not display:
        return result
    chart_id = result.get("chartid")
    if isinstance(chart_id, str) and re.fullmatch(r"[A-Za-z0-9-]{1,40}", chart_id):
        #site draws chart when aavso renderer fails
        return {"host": host, "chart_id": chart_id, "image_url": "/api/finder-chart?" + urlencode({"planet_name": planet.strip()})}
    atlas = "https://skyview.gsfc.nasa.gov/"
    if result.get("ra") is not None and result.get("dec") is not None:
        atlas = "https://skyview.gsfc.nasa.gov/cgi-bin/images?" + urlencode({"Survey": "DSS2 Red", "Position": f"{result['ra']},{result['dec']}",
            "Coordinates": "J2000", "Size": "0.940667", "Pixels": "900", "Scaling": "Log", "Return": "GIF", "Draw": "color yellow,thick 2,circle 0 0 18"})
    return {"host": host, "error": "AAVSO finder chart is unavailable. Retry or use NASA SkyView; manual star selection remains available.", "atlas_url": atlas}


def _wcs_path(root, reference, calibrated):
    identity = [reference["reference_file"], reference["revision"], bool(calibrated)]
    return root / f"browser-wcs-{hashlib.sha256(json.dumps(identity).encode()).hexdigest()}.json"


def _reference_image(root, request):
    from app.calibration import calibrate_reference
    from app.color_camera import read_identification_image
    from app.reference_context import reference_context
    reference = reference_context(root / "dataset", request["reference_file"], request["revision"])
    path = root / "dataset" / reference["reference_file"]
    if request.get("calibrated"):
        path, _ = calibrate_reference(root / "dataset", reference)
    data, header = read_identification_image(path, calibrated=request.get("calibrated", False))
    return reference, data, header


def export_solve(root, request, *, local_copy=False):
    from astropy.io import fits
    from app.astrometry import header_wcs_hints, solve_hints
    from app.image_analysis import image_too_large
    _, data, header = _reference_image(root, request)
    if data.ndim != 2 or image_too_large(data.shape[1], data.shape[0], header=header):
        raise ValueError("Choose a reference frame up to 16 megapixels for server plate solving.")
    destination = root / "browser-reference.fits"
    if local_copy:
        #copy stays on this device
        fits.PrimaryHDU(data=data).writeto(destination, overwrite=True)
        return {"path": str(destination), "header": header.tostring()}
    #keep pixel coordinates drop headers
    fits.PrimaryHDU(data=np.asarray(data, dtype=np.float32)).writeto(destination, overwrite=True)
    hints = solve_hints(header, data.shape[1], data.shape[0])
    allowed = {"center_ra", "center_dec", "radius", "scale_lower", "scale_upper", "scale_est", "scale_err"}
    #header position goes as eight numbers
    return {"path": str(destination), "hints": {**{key: value for key, value in hints.items() if key in allowed}, **header_wcs_hints(header)}}


def adopt_solve(root, request):
    from astropy.io import fits
    from astropy.wcs import WCS
    reference, data, _ = _reference_image(root, request)
    result = request["solution"]
    if (result.get("state") != "succeeded" or result.get("reference_file") != reference["reference_file"]
            or result.get("frame_review_revision") != reference["revision"]
            or result.get("planet_name") != request["planet_name"]
            or result.get("calibrated") != bool(request.get("calibrated"))
            or (result.get("width"), result.get("height")) != (data.shape[1], data.shape[0])):
        raise ValueError("This plate solution belongs to another reference frame. Solve the selected frame again.")
    text = result.get("wcs_header", "")
    if not isinstance(text, str) or not 0 < len(text) <= 262144 or hashlib.sha256(text.encode()).hexdigest() != result.get("wcs_sha256"):
        raise ValueError("The returned plate solution failed its integrity check.")
    wcs = WCS(fits.Header.fromstring(text), fix=False).celestial
    matrix = wcs.pixel_scale_matrix
    if not wcs.has_celestial or not np.isfinite(matrix).all() or abs(np.linalg.det(matrix)) < 1e-20:
        raise ValueError("The returned plate solution has invalid celestial coordinates.")
    points = np.array([[0., 0.], [data.shape[1]-1., data.shape[0]-1.], [(data.shape[1]-1)/2, (data.shape[0]-1)/2]])
    sky = wcs.all_pix2world(points, 0)
    recovered = wcs.all_world2pix(sky, 0)
    if not np.isfinite(sky).all() or not np.isfinite(recovered).all() or not np.allclose(points, recovered, atol=.05, rtol=0):
        raise ValueError("The returned plate solution does not preserve reference-frame coordinates.")
    _wcs_path(root, reference, request.get("calibrated")).write_text(json.dumps(result))
    return solve(root, request)


def reference_wcs(root, reference, calibrated, header, shape=None):
    from astropy.io import fits
    from astropy.wcs import WCS
    saved = read_json(_wcs_path(root, reference, calibrated))
    if not saved and shape is not None:
        #reuse verified solve of other version
        other = read_json(_wcs_path(root, reference, not calibrated))
        if (other and other.get("geometry_preserved") is True
                and (other.get("width"), other.get("height")) == (shape[1], shape[0])):
            saved = {**other, "calibrated": bool(calibrated)}
    return WCS(fits.Header.fromstring(saved["wcs_header"]) if saved else header).celestial, saved


IOO_VALIDATION_VERSION = 1


def _ioo_guides(root, saved, reference, data, header, wcs, *, verify=False):
    """keep verified auto guides separate from manual solves"""
    from astropy.wcs import WCS
    from app.execution_workspace import checked_wcs, write_json
    from app.guided_astrometry import solve as guided_solve

    if (not saved or saved.get("solver") != "astap" or saved.get("requested_solver") != "auto"
            or saved.get("state") != "succeeded" or saved.get("reference_file") != reference["reference_file"]
            or saved.get("frame_review_revision") != reference["revision"] or data.shape != (2056, 2048)):
        return None
    frame = {"width": data.shape[1], "height": data.shape[0]}
    identity = {**frame, "reference_file": reference["reference_file"], "frame_review_revision": reference["revision"],
                "calibrated": saved.get("calibrated"), "superseded_wcs_sha256": saved.get("wcs_sha256"),
                "ioo_validation_version": IOO_VALIDATION_VERSION}
    path = root / f"ioo-guides-{hashlib.sha256(json.dumps(identity).encode()).hexdigest()}.json"
    try:
        checked_wcs(saved, frame)
    except (ValueError, TypeError, KeyError, RuntimeError):
        return None
    try:
        cached = read_json(path)
        if (isinstance(cached, dict) and cached.get("solver") == "gaia-pattern"
                and all(cached.get(key) == value for key, value in identity.items())):
            return WCS(checked_wcs(cached, frame)).celestial, cached
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        pass
    if not verify:
        return None
    try:
        corrected, metrics = guided_solve(data, header, saved.get("planet_name"), ioo_challenge=wcs)
        text = corrected.tostring()
        solution = {**identity, **metrics, "solver": "gaia-pattern", "state": "succeeded",
                    "geometry_preserved": True, "wcs_header": text, "wcs_sha256": hashlib.sha256(text.encode()).hexdigest()}
        validated = WCS(checked_wcs(solution, frame)).celestial
        write_json(path, solution)
        return validated, solution
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, np.linalg.LinAlgError):
        #retain the reviewed solution on uncertainty
        return None


def _soi_guides(root, saved, reference, data, header, wcs, planet, *, guides=None, selected=None, raw=None):
    """verify the target on the opposite detector"""
    from astropy.coordinates import SkyCoord
    from astropy.wcs import WCS
    from app.astrometry import solved_columns
    from app.comparison_stars import measure_star, saturation_limit
    from app.execution_workspace import checked_wcs, write_json
    from app.guided_astrometry import soi_pair_geometry, solve as guided_solve
    from app.noirlab_metadata import SOI_LAYOUTS

    if (not saved or saved.get("solver") != "gaia-pattern" or saved.get("requested_solver", "auto") != "auto"
            or saved.get("state") != "succeeded" or saved.get("planet_name") != planet
            or saved.get("reference_file") != reference["reference_file"]
            or saved.get("frame_review_revision") != reference["revision"]
            or not re.fullmatch(r"science/noirlab-[a-f0-9]{32}\.fits\.fz", reference["reference_file"])
            or data.shape != (2028, 2048) or header.get("NLLAYOUT") not in SOI_LAYOUTS
            or str(header.get("INSTRUME")).strip().lower() != "soi" or not header.get("DATE-OBS")
            or wcs.wcs.name not in ("SOI-LEFT", "SOI-RIGHT")):
        return None
    frame = {"width": data.shape[1], "height": data.shape[0]}
    identity = {**frame, "reference_file": reference["reference_file"], "frame_review_revision": reference["revision"],
                "planet_name": planet, "calibrated": saved.get("calibrated"), "soi_validation_version": 1,
                "superseded_wcs_sha256": saved.get("wcs_sha256")}
    path = root / f"soi-guides-{hashlib.sha256(json.dumps(identity).encode()).hexdigest()}.json"
    expected = None
    errors = (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RuntimeError, np.linalg.LinAlgError)
    try:
        checked_wcs(saved, frame)
        if guides is not None:
            ra = guides["ra"]
            unit = "hourangle" if isinstance(ra, str) and ":" in ra else "deg"
            target = SkyCoord(ra, guides["dec"], unit=(unit, "deg"))
            expected = [float(target.ra.deg), float(target.dec.deg)]
            x, y = wcs.all_world2pix([expected], 0)[0]
            opposite = -80 <= x < 1024 if wcs.wcs.name == "SOI-RIGHT" else 1024 <= x < 2128
            if not opposite or not -24 <= y < 2052:
                return None
    except errors:
        return None

    def verify(solution):
        if (not isinstance(solution, dict) or solution.get("solver") != "gaia-pattern"
                or solution.get("state") != "succeeded"
                or any(solution.get(key) != value for key, value in identity.items())
                or expected is not None and solution.get("soi_target_degrees") != expected):
            return None
        partner = WCS(checked_wcs(solution, frame)).celestial
        left, right = (wcs, partner) if wcs.wcs.name == "SOI-LEFT" else (partner, wcs)
        if (left.wcs.name != "SOI-LEFT" or right.wcs.name != "SOI-RIGHT"
                or not soi_pair_geometry(left, right, frame["width"], frame["height"])):
            return None
        x, y = partner.all_world2pix([solution["soi_target_degrees"]], 0)[0]
        start, end = solved_columns(partner, frame["width"])
        if (not start + 20 <= x < end - 20 or not 20 <= y < frame["height"] - 20
                or selected is not None and np.hypot(x - selected[0], y - selected[1]) > 5):
            return None
        original, detector = raw, header
        if original is None and saved.get("calibrated"):
            from app.color_camera import read_identification_image
            original, detector = read_identification_image(root / "dataset" / reference["reference_file"])
        measure_star(data, x, y, raw=original, saturation=saturation_limit(detector))
        return partner, solution

    try:
        if cached := verify(read_json(path)):
            return cached
    except errors:
        pass
    if expected is None:
        return None
    try:
        corrected, metrics = guided_solve(data, header, planet, soi_target=expected)
        text = corrected.tostring()
        solution = {**identity, **metrics, "solver": "gaia-pattern", "state": "succeeded",
                    "geometry_preserved": True, "soi_target_degrees": expected,
                    "wcs_header": text, "wcs_sha256": hashlib.sha256(text.encode()).hexdigest()}
        if verified := verify(solution):
            write_json(path, solution)
            return verified
    except errors:
        pass
    return None


def solve(root, request):
    """project header or requested server solve"""
    from astropy.wcs.utils import proj_plane_pixel_scales
    from app.astrometry import project_chart
    from app.image_orientation import image_chart_geometry
    reference, data, header = _reference_image(root, request)
    wcs, saved = reference_wcs(root, reference, request.get("calibrated"), header, data.shape)
    original = None
    if request.get("automatic_ioo") is True and saved and saved.get("solver") == "astap":
        replacement = _ioo_guides(root, saved, reference, data, header, wcs, verify=True)
        if replacement:
            original = wcs
            wcs, saved = replacement
    result = {**(saved or {}), "reference_file": reference["reference_file"], "frame_review_revision": reference["revision"],
        "planet_name": request["planet_name"], "catalog_host": request["planet_name"], "configured": True,
        "astap_configured": False, "local_astrometry_configured": False, "nova_configured": False,
        "width": data.shape[1], "height": data.shape[0], "calibrated": request.get("calibrated", False), "markers": []}
    if request.get("automatic_ioo") is True:
        result["automatic_ioo"] = True
    automatic_soi = request.get("automatic_soi") is True and request.get("solver", "auto") == "auto" and not request.get("force")
    if automatic_soi:
        result["automatic_soi"] = True
    if not wcs.has_celestial:
        return {**result, "state": "idle", "message": "This frame has no celestial WCS. Plate solve this reference frame or select the target manually."}
    geometry = image_chart_geometry(wcs if saved else header, data.shape[1], data.shape[0])
    if not geometry["chart_orientation"] or geometry["chart_nominal"]:
        return {**result, "state": "idle", "message": "Plate solve this frame to align its catalog guides."}
    result.update(geometry)
    if (request.get("warm_comparisons") is True and saved and saved.get("state") == "succeeded"
            and saved.get("solver") in ("astap", "gaia-pattern", "local-astrometry.net")
            and request.get("solver", "auto") == "auto" and not request.get("force")):
        try:
            from app.comparison_stars import warm_comparison_field
            warm_comparison_field(wcs, data.shape)
        except Exception:
            pass  #suggestions retain normal catalog lookup
    if request.get("status_only") or (not saved and request.get("defer_header_guides") is True):
        #review needs wcs identity without lookup
        if not saved and request.get("defer_header_guides") is True:
            result["pixel_scale"] = float(np.mean(proj_plane_pixel_scales(wcs))) * 3600
        return {**result, "state": "succeeded", "solver": saved["solver"] if saved else "header",
                "message": "Plate solved." if saved else "FITS header coordinates available.",
                "reference_status_only": True, "catalog_state": "pending",
                "wcs_sha256": saved["wcs_sha256"] if saved else hashlib.sha256(wcs.to_header().tostring().encode()).hexdigest()}
    try:
        guides = chart(root, request["planet_name"])
    except (OSError, ValueError, KeyError, TypeError):
        guides = {}
    #keep the measured gaia target
    position = saved.get("target_position") if saved else None
    if (automatic_soi and header.get("NLLAYOUT") == "soi-567" and isinstance(position, dict)
            and saved.get("solver") == "gaia-pattern" and saved.get("planet_name") == request["planet_name"]
            and wcs.wcs.name in ("SOI-LEFT", "SOI-RIGHT") and "position_epoch" in position
            and all(isinstance(position.get(key), (int, float)) for key in ("ra", "dec"))
            and np.allclose(wcs.wcs.crval, [position["ra"], position["dec"]], rtol=0, atol=1e-9)):
        guides = {**guides, "ra": position["ra"], "dec": position["dec"]}
    if original is not None:
        previous = [marker["pixel"] for marker in project_chart(original, guides, data.shape[1], data.shape[0])
                    if marker.get("kind") == "catalog-target"]
        if len(previous) == 1:
            result["superseded_target"] = [int(np.floor(value + .5)) for value in previous[0]]
    markers = project_chart(wcs, guides, data.shape[1], data.shape[0])
    if automatic_soi and guides and not any(marker["kind"] == "catalog-target" for marker in markers):
        replacement = _soi_guides(root, saved, reference, data, header, wcs, request["planet_name"], guides=guides)
        if replacement:
            wcs, saved = replacement
            result.update(saved)
            result.update(image_chart_geometry(wcs, data.shape[1], data.shape[0]))
            markers = project_chart(wcs, guides, data.shape[1], data.shape[0])
    return {**result, "state": "succeeded", "solver": saved["solver"] if saved else "header", "configured": True,
        "message": "Plate solved." if saved
                   else "Catalog guides projected using the FITS header WCS. Verify them against the image; no new plate solve was performed.",
        "catalog_state": "ready" if guides else "unavailable", "chart_projection_version": 4 if saved else 1,
        "pixel_scale": float(np.mean(proj_plane_pixel_scales(wcs))) * 3600,
        "wcs_sha256": saved["wcs_sha256"] if saved else hashlib.sha256(wcs.to_header().tostring().encode()).hexdigest(),
        "markers": markers}


def solve_local(root, request):
    reference, data, header = _reference_image(root, request)
    wcs, saved = reference_wcs(root, reference, request.get('calibrated'), header, data.shape)
    #header coordinates are only hints
    if saved and wcs.has_celestial and not request.get('force'):
        return solve(root, request)
    solution = match_reference(data, header, {**request, "reference_file": reference["reference_file"], "revision": reference["revision"]})
    return adopt_solve(root, {**request, 'solution': solution}) if solution['state'] == 'succeeded' else solution


def match_reference(data, header, request):
    from app.guided_astrometry import solve as guided_solve, NoGuidedSolution
    from app.astrometry import solve_hints
    emit(message='Matching reference stars…')
    hints = solve_hints(header, data.shape[1], data.shape[0])
    scale = request.get('pixel_scale')
    if isinstance(scale, (int, float)) and not isinstance(scale, bool) and np.isfinite(scale) and 0 < scale < 1000:
        hints = {key: value for key, value in hints.items() if key not in ('scale_lower', 'scale_upper')}
        hints.update(scale_est=float(scale), scale_err=25)
    try:
        solved, metrics = guided_solve(data, header, request['planet_name'], hints=hints,
            progress=lambda message: emit(message=message))
    except NoGuidedSolution as error:
        emit(message=str(error))
        return {'state': 'idle', 'message': 'No verified plate solution is available yet.'}
    text = solved.tostring()
    return {**metrics, 'state': 'succeeded', 'solver': 'gaia-pattern', 'geometry_preserved': True,
        'reference_file': request['reference_file'], 'frame_review_revision': request['revision'],
        'planet_name': request['planet_name'], 'calibrated': bool(request.get('calibrated')),
        'width': data.shape[1], 'height': data.shape[0], 'wcs_header': text,
        'wcs_sha256': hashlib.sha256(text.encode()).hexdigest()}


def suggestions(root, request):
    from scipy.ndimage import maximum_filter
    from app.comparison_stars import (candidate_identity, reference_candidates, recommend, measure_star,
                                      saturation_limit, check_recommendations, suggestion_outcome)
    from app.calibration import read_image, calibrate_reference
    from app.color_camera import identification_pixels
    from app.reference_context import reference_context
    from app.models import ComparisonSuggestionRequest
    parsed = ComparisonSuggestionRequest.model_validate(request)
    event = Event()
    reference = reference_context(root / "dataset", parsed.reference_file, parsed.revision)
    original, header = read_image(root / "dataset" / parsed.reference_file)
    path = root / "dataset" / parsed.reference_file
    if parsed.calibrated:
        path, _ = calibrate_reference(root / "dataset", reference)
    data, _ = read_image(path, calibrated=parsed.calibrated)
    data, raw = identification_pixels(data, header), identification_pixels(original, header)
    wcs, saved = reference_wcs(root, reference, parsed.calibrated, header, data.shape)
    digest = saved["wcs_sha256"] if saved else hashlib.sha256(wcs.to_header().tostring().encode()).hexdigest()
    if request.get("wcs_digest") and request["wcs_digest"] != digest:
        replacement = _ioo_guides(root, saved, reference, data, header, wcs)
        if not replacement:
            replacement = _soi_guides(root, saved, reference, data, header, wcs, parsed.planet_name,
                                       selected=parsed.target, raw=raw)
        if not replacement or replacement[1]["wcs_sha256"] != request["wcs_digest"]:
            raise ValueError("The plate solution changed. Check comparison stars on the current reference.")
        wcs, saved = replacement
        digest = saved["wcs_sha256"]
    def compute():
        if wcs.has_celestial:
            return recommend(data, raw, header, wcs, parsed.target, parsed.filter_name, parsed.method, event,
                             lambda message: emit(message=message))
        finite = data[np.isfinite(data)]
        if not finite.size:
            raise ValueError("No finite image pixels")
        sky = float(np.median(finite))
        noise = max(float(1.4826 * np.median(np.abs(finite - sky))), .01)
        values = np.where(np.isfinite(data), data, -np.inf)
        ys, xs = np.nonzero((values == maximum_filter(values, size=9)) & (values > sky + 8 * noise))
        indices = np.argsort(values[ys, xs])[::-1][:2000]
        limit = saturation_limit(header)
        target = measure_star(data, *parsed.target, raw=raw, saturation=limit, min_snr=5)
        candidates = []
        for i in indices:
            x, y = int(xs[i]), int(ys[i])
            if np.hypot(x - parsed.target[0], y - parsed.target[1]) < 12:
                continue
            try:
                star = measure_star(data, x, y, raw=raw, saturation=limit)
            except ValueError:
                continue
            if any(np.linalg.norm(np.subtract(star["pixel"], other["pixel"])) < 6 for other in candidates):
                continue
            ratio = min(star["flux"], target["flux"]) / max(star["flux"], target["flux"])
            candidates.append({**star, "source": "Image", "label": f"Image {len(candidates) + 1}",
                "score": ratio + min(1., star["snr"] / 200), "magnitude": None, "magnitude_band": None,
                "reasons": ["Measured in this image; catalog color and variability are unavailable"]})
        candidates.sort(key=lambda candidate: candidate["score"], reverse=True)
        return {"stars": candidates[:10], "warnings": ["No celestial WCS: image-only suggestions. Review the field and run comparison diagnostics before reducing."],
                  "rejected": [], "message": f"Measured {len(candidates[:10])} image-based comparison candidates."}

    result = reference_candidates(root / "dataset", candidate_identity(parsed, digest, shape=data.shape), compute)
    from app.frame_exclusions import load_exclusions
    excluded = load_exclusions(root, read_json(root / "observation-review.json"), parsed.revision)
    result = check_recommendations(root / "dataset", parsed.reference_file, parsed.revision, parsed.target,
                                  excluded, result, event,
                                  lambda message, completed=None, total=None: emit(message=message, **(
                                      {"completed": completed, "total": total} if completed is not None else {})),
                                  spread=parsed.spread_frames)
    return {**suggestion_outcome(result), "reference_file": parsed.reference_file, "frame_review_revision": parsed.revision,
        "planet_name": parsed.planet_name, "target": list(parsed.target), "filter_name": parsed.filter_name,
        "calibrated": parsed.calibrated, "method": parsed.method, "width": data.shape[1], "height": data.shape[0]}


def diagnostics_status(root, request):
    from app.comparison_diagnostics import diagnostics
    from app.models import ComparisonDiagnosticsRequest
    return diagnostics.status(root / "dataset", ComparisonDiagnosticsRequest.model_validate(request))


def diagnostics(root, request):
    from app.models import ComparisonDiagnosticsRequest
    from app.comparison_diagnostics import diagnose, diagnostics as manager
    parsed = ComparisonDiagnosticsRequest.model_validate(request)
    dataset = root / "dataset"
    saved = manager.status(dataset, parsed)
    if saved["state"] == "succeeded":
        return saved
    path, frames, identity = manager.context(dataset, parsed)
    emit(completed=0, total=len(frames), message=f"Measuring comparison stars: 0 of {len(frames)}")
    result = diagnose(dataset, parsed, frames, Event(),
        lambda completed, total: emit(completed=completed, total=total, message=f"Measuring comparison stars: {completed} of {total}"))
    completed = {**result, "state": "succeeded", "request": identity,
                 "completed_frames": len(frames), "total_frames": len(frames), "message": "Comparison diagnostics completed"}
    manager.write(path, completed)
    return completed


class Log(io.TextIOBase):
    IMMEDIATE = ("EXOPLANET_WORLD_", "Traceback", "Error:", "Warning:", "ERROR", "WARNING",
                 "Fitting a Light Curve Model", "FINAL PLANETARY PARAMETERS")

    def __init__(self, path):
        self.file = path.open("w", buffering=1)
        self.quick_look_path = path.parent / "quick-look.json"
        self.quick_look_sent = False
        self.registration_path = path.parent / "quick-look.registration.json"
        self.registration_sent = None
        #final fit prints its own percentage
        self.sampling = False
        self.sampled = None
        self.trials = False
        self.pending = []
        self.pending_size = 0
        self.next_update = 0

    def trial_progress(self, active):
        #send logs before progress changes
        if self.pending:
            lines = self.pending
            self.pending, self.pending_size = [], 0
            emit(log="\n".join(lines))
        self.trials = active

    def write(self, text):
        self.file.write(text)
        if text.strip():
            line = text[-8000:]
            if self.trials:
                #batch frequent trial logs only
                now = monotonic()
                if (now < self.next_update and self.pending_size + len(line) < 8000
                        and not any(token in text for token in self.IMMEDIATE)):
                    self.pending.append(line)
                    self.pending_size += len(line) + 1
                    return len(text)
                self.trial_progress(True)
                self.next_update = now + 0.08
            emit(log=line)
            for match in re.finditer(r"EXOPLANET_WORLD_STAGE: (\d+)\t([^\r\n]+)", text):
                emit(progress=int(match[1]), message=match[2])
            if "Fitting a Light Curve Model to Your Data" in text:
                self.sampling, self.sampled = True, None
                emit(progress=84, message="EXOTIC posterior fit · current pass 0%")
            if "FINAL PLANETARY PARAMETERS" in text:
                self.sampling = False
            if self.sampling:
                #same sampler line the server reads
                values = re.findall(r"Z=[^()\r\n]*\(([0-9]+(?:\.[0-9]+)?)%\)", text)
                percent = int(float(values[-1])) if values else None
                if percent is not None and 0 <= percent <= 100 and percent != self.sampled:
                    self.sampled = percent
                    #overall bar never moves back
                    self.fit_progress = max(getattr(self, "fit_progress", 84), min(92, 84 + round(8 * percent / 100)))
                    emit(progress=self.fit_progress, message=f"EXOTIC posterior fit · current pass {percent}%")
            if not self.quick_look_sent and self.quick_look_path.is_file():
                self.quick_look_sent = True
                emit(quickLook=read_json(self.quick_look_path))
            elif not self.quick_look_sent:
                #send each registration version once
                try:
                    stamp = self.registration_path.stat().st_mtime_ns
                except OSError:
                    stamp = None
                if stamp is not None and stamp != self.registration_sent:
                    self.registration_sent = stamp
                    try:
                        emit(quickLook=read_json(self.registration_path))
                    except (OSError, ValueError):
                        pass
        return len(text)

    def flush(self):
        self.file.flush()


def reduce(root, request):
    from browser_support import browser_progress
    from app.models import ReductionRequest
    from app.runner import inspect_observation, _artifacts, _validate_exotic_output, _create_submission_package, quality_from_output, exotic_failure_message
    from app.exotic_process import reduction_main, captured_logging
    refit = bool(request.get("report"))
    output = root / "output"
    source = root / "source" / ("input.txt" if refit else "input.zip")
    parsed = ReductionRequest(job_id=root.name, archive_path=source.relative_to(ROOT).as_posix(),
        observer_code=request["observerCode"], selection=request.get("selection"), refit=request.get("settings"))
    if parsed.selection and not refit:
        from app.exotic_fit_validation import validate_frame_count
        review = read_json(root / "observation-review.json")
        if review:
            excluded = set(parsed.selection.excluded_frames)
            validate_frame_count(sum(f["path"] not in excluded for f in review["frames"]))
    if output.exists():
        shutil.rmtree(output)
    emit(progress=19, message="Preparing calibrated science frames")
    metadata = inspect_observation(parsed, build_initialization=True,
        inspection_progress=lambda _fraction, message: emit(progress=19, message=message))
    if not refit:
        initialization = read_json(Path(metadata.initialization_path))
        scale = initialization["optional_info"]["Pixel Scale (Ex: 5.21 arcsecs/pixel)"] or request.get("pixelScale") or image_scale(root, parsed.selection.reference_frame)
        if not isinstance(scale, (int, float)) or isinstance(scale, bool) or not np.isfinite(scale) or not 0 < scale < 1000:
            raise ValueError("Enter the verified image scale in arcseconds per pixel before starting EXOTIC.")
        initialization["optional_info"]["Pixel Scale (Ex: 5.21 arcsecs/pixel)"] = scale
        Path(metadata.initialization_path).write_text(json.dumps(initialization, allow_nan=False))
    initialization = read_json(Path(metadata.initialization_path))
    initialization["user_info"]["Observing Notes"] += " Executed in a browser with Pyodide 0.26.4 and UltraNest 3.6.5."
    Path(metadata.initialization_path).write_text(json.dumps(initialization, allow_nan=False))
    from app.science_protocol import record
    record(root, globals().get("runtime_sha256"))
    #release cached pixels before fitting
    shutil.rmtree(root / "preview-calibration", ignore_errors=True)
    if not (root / "science-input/lco-inputs.json").is_file():
        shutil.rmtree(root / "dataset", ignore_errors=True)
    (root / "browser-execution.json").write_text(json.dumps({"version": 1, "exotic": "4.3.1", "runtime": "Pyodide 0.26.4",
        "sampler": "UltraNest 3.6.5", "runtime_sha256": globals().get("runtime_sha256"),
        "numpy": np.__version__, "photometry": "Photutils 2.0.2 (WebAssembly)", "source_sha256": request.get("sourceSha256")}))
    os.environ["EXOPLANET_WORLD_JOB_ROOT"] = str(root)
    previous = Path.cwd()
    args = sys.argv
    log = Log(root / "exotic.log")
    emit(progress=20, message="Running EXOTIC 4.3.1")
    try:
        import builtins
        original_input = builtins.input
        def missing_input(prompt=""):
            raise ValueError("EXOTIC needs additional observation metadata: " + str(prompt))
        builtins.input = missing_input
        os.chdir(root)
        from app.planet_parameters import catalog_mode
        sys.argv = ["exotic", "-pre" if refit else "-red", metadata.initialization_path, catalog_mode(metadata.initialization_path, refit=refit)]
        mode = request.get("verifyLcoMotion")
        motion = staged_lco_motion(root, parsed.selection, catalog=mode == "catalog") if not refit and (mode is True or mode == "catalog") else {}
        with redirect_stdout(log), redirect_stderr(log), captured_logging(), browser_progress(root, log.trial_progress), use_lco_motion(motion):
            result = reduction_main()
        if result:
            log.flush()
            failure = exotic_failure_message((root / "exotic.log").read_text(), root)
            raise ValueError(failure or "EXOTIC could not complete this reduction. Review the browser EXOTIC log.")
        _validate_exotic_output(output)
        _create_submission_package(output)
    finally:
        builtins.input = original_input
        sys.argv = args
        os.chdir(previous)
        log.file.close()
        import matplotlib.pyplot as plt
        plt.close("all")
    from app.local_results import safe_result_path
    return {"metadata": metadata.model_dump(mode="json"), "artifacts": [artifact.model_dump(mode="json") for artifact in _artifacts(root) if safe_result_path(artifact.path)],
            "quality": quality_from_output(output).model_dump(mode="json")}


def snapshot(root, destination):
    #skip bulky folders when archiving
    skipped = {"source", "dataset", "science-input", "preview-calibration", "calibration-input", "previews", "previous-attempts"}
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for top in sorted(root.iterdir()):
            if top.name in skipped:
                continue
            for path in [top, *sorted(top.rglob("*"))] if top.is_dir() and not top.is_symlink() else [top]:
                if path.is_file():
                    archive.write(path, path.relative_to(root).as_posix())


def lco_peak(hdus, pixel):
    x, y = np.rint(pixel).astype(int)
    if min(x, y, hdus["SCI"].shape[1]-1-x, hdus["SCI"].shape[0]-1-y) < 65:
        return None
    region = hdus["SCI"].section[y-65:y+66, x-65:x+66].astype(float)
    #require several bright adjacent pixels
    if not np.isfinite(region).all():
        return None
    sky = np.median(region)
    noise = max(1., 1.4826*np.median(np.abs(region-sky)))
    pairs = region[:-1, :-1] + region[1:, :-1] + region[:-1, 1:] + region[1:, 1:]
    j, i = np.unravel_index(pairs.argmax(), pairs.shape)
    if min(i, j) < 6 or max(i, j) > 123 or pairs[j, i] < 4*sky + 40*noise:
        return None
    u, v = x+i-65, y+j-65
    if hdus["BPM"].section[v-2:v+3, u-2:u+3].any():
        return None
    core = np.maximum(region[j-5:j+6, i-5:i+6]-sky-2*noise, 0.)
    if core.max() <= 0 or core.sum() < 8*core.max():
        return None
    dy, dx = (np.indices(core.shape)*core).sum(axis=(1, 2))/core.sum()-5
    return np.array([u+dx, v+dy])


def aligned_lco_frames(dataset, files, reference, target, motion=None):
    from astropy.io import fits
    from app.lco_pixels import is_banzai
    import sep
    if not files or len(files) > 320:
        return []
    with fits.open(dataset / reference, memmap=False) as hdus:
        hdr = hdus["SCI"].header
        keys = ("TELESCOP", "INSTRUME", "FILTER", "EXPTIME", "NAXIS1", "NAXIS2")
        if (not is_banzai(hdr) or str(hdr.get("WCSERR")) not in ("0", "0.0")
                or any(hdr.get(k) in (None, "") for k in keys) or hdr["NAXIS1"]*hdr["NAXIS2"] > 6500000):
            return []
        origin = lco_peak(hdus, target)
        if origin is None or np.linalg.norm(origin-target) > 4:
            return []
        pixels = np.array(hdus["SCI"].data, dtype=np.float32, order="C", copy=True)
        mask = (hdus["BPM"].data != 0) | ~np.isfinite(pixels)
        sky = sep.Background(pixels, mask=mask)
        sky.subfrom(pixels)
        catalog = sep.extract(pixels, 8., err=max(1., sky.globalrms), minarea=6, mask=mask)
        del pixels, mask, sky
        anchors = []
        for row in catalog[np.argsort(-catalog["flux"])[:60]]:
            point = np.array([row["x"], row["y"]])
            if (row["flag"] or row["b"] < .8 or row["a"] > 5 or row["a"] > 1.8*row["b"]
                    or any(np.linalg.norm(point-p) < 150 for p in [origin, *anchors])):
                continue
            peak = lco_peak(hdus, point)
            if peak is not None and np.linalg.norm(peak-point) < 2:
                anchors.append(peak)
            if len(anchors) == 6:
                break
    if len(anchors) < 4:
        return []
    accepted = []
    for name in files:
        if Path(name).is_absolute() or ".." in Path(name).parts or name == reference:
            continue
        try:
            with fits.open(dataset / name, memmap=False) as hdus:
                header = hdus["SCI"].header
                if (not is_banzai(header) or str(header.get("WCSERR")) != "4"
                        or any(header.get(k) != hdr[k] for k in keys)):
                    continue
                pairs = [(p, q-p) for p in anchors if (q := lco_peak(hdus, p)) is not None]
                if len(pairs) < 4:
                    continue
                positions, offsets = map(np.asarray, zip(*pairs))
                shift = np.median(offsets, axis=0)
                matched = positions[np.linalg.norm(offsets-shift, axis=1) < 1.5]
                if (len(matched) < 4 or np.linalg.svd(matched-matched.mean(axis=0), compute_uv=False).min() < 80):
                    continue
                #test target independently of field motion
                measured = lco_peak(hdus, origin)
                if measured is not None and np.linalg.norm(measured-origin-shift) < 1.5:
                    accepted.append(name)
                    if motion is not None:
                        motion[name] = tuple(map(float, shift))
        except (OSError, ValueError, TypeError, IndexError, KeyError, np.linalg.LinAlgError):
            continue
    return accepted


_lco_motion = None


def _catalog_solution(root, reference, revision, planet):
    from app.execution_workspace import checked_wcs
    from app.reference_context import review_revision
    review = read_json(root / "observation-review.json")
    frame = next((f for f in review["frames"] if f["path"] == reference), None)
    if not frame or not planet or frame.get("error") or review_revision(review) != revision:
        return None
    #only accept independent plate solutions
    for calibrated in (False, True):
        path = _wcs_path(root, {"reference_file": reference, "revision": revision}, calibrated)
        saved = read_json(path, {})
        if (saved.get("state") != "succeeded" or saved.get("superseded")
                or saved.get("solver") not in ("astap", "gaia-pattern", "local-astrometry.net", "astrometry.net")
                or saved.get("reference_file") != reference or saved.get("frame_review_revision") != revision
                or saved.get("planet_name") != planet or bool(saved.get("calibrated")) != calibrated
                or (calibrated and not saved.get("geometry_preserved"))):
            continue
        checked_wcs(saved, frame)
        return saved["wcs_sha256"]
    return None


def checked_catalog_motion(root, files, reference, revision, target, planet):
    from app.lco_registration import catalog_motion
    digest = _catalog_solution(root, reference, revision, planet)
    if not digest or reference not in files:
        return {}, None
    return catalog_motion(root / "dataset", files, reference, target), digest


def staged_lco_motion(root, selection, *, catalog=False):
    #match the reviewed selection exactly
    from app.lco_registration import CatalogMotion
    from app.reference_context import review_revision
    if not selection:
        return {}
    reference = selection.reference_frame
    files = read_json(root / "science-input/lco-inputs.json", {}).get("files", {})
    if files.get("000000.fits", {}).get("source") != "dataset/" + reference:
        raise ValueError("The first image must match the verified reference. Review the selected frames.")
    review = read_json(root / "observation-review.json")
    revision = review_revision(review)
    sources = [item["source"].removeprefix("dataset/") for item in files.values()]
    digest = None
    if catalog:
        from app.exotic_fit_validation import MINIMUM_FIT_FRAMES
        retained = [f["path"] for f in review["frames"] if f["path"] not in selection.excluded_frames]
        expected = {f"{i:06d}.fits": "dataset/" + path for i, path in enumerate(retained)}
        if len(retained) < MINIMUM_FIT_FRAMES or expected != {name: item.get("source") for name, item in files.items()}:
            raise ValueError("The staged images do not match the verified selection.")
        digest = _catalog_solution(root, reference, revision, selection.planet_name)
        if not digest:
            raise ValueError("The independent reference solution is no longer available.")
    identity = (root, revision, reference, tuple(selection.target), selection.planet_name if catalog else None)
    if _lco_motion and _lco_motion[:5] == identity:
        if digest != _lco_motion[5]:
            raise ValueError("The reference solution changed after alignment.")
        shifts = _lco_motion[6]
    else:
        #recheck after a browser worker restart
        shifts = {}
        if catalog:
            from app.lco_registration import catalog_motion
            shifts = catalog_motion(root / "dataset", sources, reference, selection.target)
        else:
            aligned_lco_frames(root / "dataset", sources, reference, selection.target, shifts)
    matches = CatalogMotion()
    for name, item in files.items():
        source = item.get("source", "").removeprefix("dataset/")
        if source in shifts and source not in selection.excluded_frames:
            matches[name] = shifts[source]
            if catalog and isinstance(shifts, CatalogMotion) and source in shifts.rings:
                matches.rings[name] = shifts.rings[source]
    if not matches or catalog and len(matches) != len(files):
        raise ValueError("The recovered images no longer match the reference. Review the selected frames.")
    print(f"Using independently verified field motion for {len(matches)} LCO images.")
    return matches


@contextmanager
def use_lco_motion(motion):
    if not motion:
        yield
        return
    from functools import partial
    from app import exotic_process, exotic_fitting
    from app.lco_registration import CatalogMotion
    from app.lco_pixels import is_banzai
    from skimage.transform import SimilarityTransform
    alignment, register = exotic_process.accelerated_alignment, exotic_fitting.register

    @contextmanager
    def verified_alignment(namespace):
        with alignment(namespace):
            search = namespace["search_wcs"]
            #failed headers can still appear celestial
            def search_wcs(file):
                if "000000.fits" in motion and Path(file).name in motion:
                    from astropy.wcs import WCS
                    return WCS(naxis=2)
                return None if Path(file).name in motion else search(file)
            namespace["search_wcs"] = search_wcs
            try:
                yield
            finally:
                namespace["search_wcs"] = search

    def verified_registration(ordinary, images, filename, first, current, x, y, comparisons):
        shift = motion.get(Path(filename).name)
        if (shift is not None and is_banzai(first) and is_banzai(current)
                and ("000000.fits" in motion or str(first.get("WCSERR")) in ("0", "0.0") and str(current.get("WCSERR")) == "4")):
            #seed centroids without resampling pixels
            return SimilarityTransform(translation=shift)
        return register(ordinary, images, filename, first, current, x, y, comparisons)

    exotic_process.accelerated_alignment = verified_alignment
    exotic_fitting.register = verified_registration
    centroid = exotic_process.guarded_centroid
    if isinstance(motion, CatalogMotion) and motion.rings:
        exotic_process.guarded_centroid = partial(centroid, rings=motion.rings)
    try:
        yield
    finally:
        exotic_process.guarded_centroid = centroid
        exotic_process.accelerated_alignment = alignment
        exotic_fitting.register = register


def dispatch(request):
    global _lco_motion
    root = root_for(request["jobId"])
    command = request["command"]
    if command.startswith("preparation-"):
        from app import browser_frame_preparation as preparation
        if command == "preparation-plan":
            return preparation.start(root, request["revision"], globals().get("runtime_sha256"))
        if command == "preparation-setup":
            plan = preparation.start(root, request["revision"])
            if plan["identity"] != request["identity"]:
                raise ValueError("Calibration inputs changed during frame preparation")
            preparation.contexts[str(root)].token = request["token"]
            return True
        if command == "preparation-source":
            return preparation.source(root, request)
        context = preparation.context_for(root, request)
        #unwatched review skips playback images
        playback = request.get("playback") is not False
        incremental = request.get("incremental") is True
        if command == "preparation-local":
            return context.commit(context.measure(request["index"], playback=playback), incremental=incremental)
        if command == "preparation-measure":
            return context.measure(request["index"], playback=playback)
        if command == "preparation-validate":
            context.validate_result(request)
            return True
        if command == "preparation-commit":
            return context.commit(request, incremental=incremental)
        raise ValueError("Unknown frame preparation operation")
    if command == "transit-model":
        from app.transit_model import saved_result, nasa_parameters
        planet = request["planet_name"]
        result = saved_result(root, planet)
        nasa, error = nasa_parameters(planet, request.get("refresh") == "true") if request.get("catalog") != "false" else (None, None)
        geometry = {key: nasa["parameters"].get(key) if nasa else None for key in ("radiusRatio", "scaledAxis", "inclination")}
        return {**{key: value["value"] if value else None for key, value in geometry.items()},
                "nasa": nasa, "result": result, "nasaError": error}
    if command == "image-scale":
        return image_scale(root, request.get("reference_file"))
    if command == "source-checksum":
        source = root / "source" / ("input.txt" if request.get("report") else "input.zip")
        with source.open("rb") as file:
            return hashlib.file_digest(file, "sha256").hexdigest()
    if command == "workspace-export":
        from app.execution_workspace import export_workspace
        return export_workspace(root)
    if command == "workspace-import":
        from app.execution_workspace import import_workspace
        restored = import_workspace(root, request["workspace"], browser=True)
        return {**restored, "pixelScale": image_scale(root)}
    if command == "inspect":
        return inspect(root, request)
    if command == "review":
        return observation_review(root, change=request if "excluded_frames" in request else None,
                                  check_gains=request.get("check_gains") == "1")
    if command == "review/preparation":
        review = observation_review(root)
        if request.get("revision") != review["revision"]:
            raise ValueError("The observation changed. Reload the review.")
        return prepare_frames(root, incremental=True)
    if command == "target-check":
        from app.models import TargetCheckRequest
        from app.target_check import check_reference_target, sampled_target_frames, SAMPLED_FRAMES
        from app.reference_context import reference_context
        reference = reference_context(root / "dataset", request.get("reference_file"), request.get("revision"))
        payload = {**request, "revision": reference["revision"]}
        verify = payload.pop("verify_sequence", False) is True
        candidates = payload.pop("check_alignment", [])
        planet = payload.pop("registration_planet", None)
        parsed = TargetCheckRequest.model_validate(payload)
        result = check_reference_target(root / "dataset", parsed.reference_file, parsed.target, parsed.revision)
        if candidates and result["state"] == "clear" and isinstance(candidates, list) and len(candidates) <= 320:
            requested = {name for name in candidates if isinstance(name, str)}
            files = [name for name in reference["files"] if name in requested]
            if planet:
                shifts, digest = checked_catalog_motion(root, files, parsed.reference_file, parsed.revision, parsed.target, planet)
                result["aligned"] = list(shifts)
                if not shifts and getattr(shifts, "alternate", None):
                    result["alternate_reference"] = shifts.alternate
            else:
                digest = None
                shifts = {}
                result["aligned"] = aligned_lco_frames(root / "dataset", files, parsed.reference_file, parsed.target, shifts)
            _lco_motion = (root, parsed.revision, parsed.reference_file, tuple(parsed.target), planet, digest, shifts)
        if verify and result["state"] != "not_applicable" and len(reference["files"]) <= 1000:
            #reuse samples and check remaining masks
            flags = result["frames"]
            flags.append({"file": parsed.reference_file, "saturated": bool(result["saturated_pixels"]),
                          "masked": bool(result["masked_pixels"] or result["nonfinite_pixels"])})
            checked = {frame["file"] for frame in flags}
            remaining = [name for name in reference["files"] if name not in checked]
            for start in range(0, len(remaining), SAMPLED_FRAMES):
                batch = remaining[start:start + SAMPLED_FRAMES]
                flags.extend(sampled_target_frames(root / "dataset", batch, parsed.reference_file, parsed.target))
            result["sequence_checked"] = True
        return result
    if command in {"frame", "calibrate"}:
        return frame(root, request, command == "calibrate" or request.get("view") == "calibrated", strict_calibration=command == "calibrate")
    if command == "chart":
        return chart(root, request["planet_name"], display=True)
    if command == "solve":
        return solve(root, request)
    if command in {"solve-export", "solve-copy"}:
        return export_solve(root, request, local_copy=command == "solve-copy")
    if command == "solve-copy-match":
        from astropy.io import fits
        with fits.open(root / "reference.fits", memmap=False) as hdul:
            return match_reference(hdul[0].data, fits.Header.fromstring(request["header"]), request)
    if command == "solve-local":
        return solve_local(root, request)
    if command == "solve-adopt":
        return adopt_solve(root, request)
    if command == "suggestions":
        return suggestions(root, request)
    if command == "diagnostics-status":
        return diagnostics_status(root, request)
    if command == "diagnostics":
        return diagnostics(root, request)
    if command == "reduce":
        return reduce(root, request)
    if command == "report":
        return read_json(root / "report-review.json")
    if command == "quick-look":
        final = root / "quick-look.json"
        return {"preview": read_json(final if final.is_file() else root / "quick-look.registration.json")}
    if command == "snapshot":
        snapshot(root, Path("/session.zip"))
        return "/session.zip"
    if command == "bundle":
        from app.local_results import export_bundle
        export_bundle(root, Path("/result.zip"), job_id=root.name, attempt=request["attempt"],
            source_sha256=request["sourceSha256"], metadata=request["metadata"])
        return "/result.zip"
    raise ValueError("Unknown browser operation")
