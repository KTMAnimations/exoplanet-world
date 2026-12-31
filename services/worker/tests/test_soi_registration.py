import ast
import importlib.util
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest

from app.exotic_fitting import guard_reference_comparisons
from app import soi_registration
from app.soi_registration import _quarter_turn, _rigid, mosaic_registration, register


def fields(turn, gap=52):
    rng = np.random.default_rng(1221)
    source = rng.uniform(120, 1890, 40) + 1j * rng.uniform(130, 1880, 40)
    origin = 1050 + 1014j
    physical = source + (source.real >= 1024) * gap
    destination = origin + turn * (physical - origin)
    keep = (np.abs(destination.real - 1050) > 60) & (np.abs(source.real - 1024) > 60)
    current = destination - (destination.real >= 1050) * gap
    return source[keep], current[keep]


def _header():
    return dict(NLLAYOUT="soi-563", NLROLE="science", TELESCOP="SOAR 4.1m", INSTRUME="SOI",
                CCDSUM="2 2", PIXSCALE=.154, NLHOST="WASP-5", NLBAND="I", EXPTIME=3., ROTATOR=171.)


def _drifting_stars():
    source = np.array([305 + 1810j, 115 + 155j, 853 + 1410j, 370 + 915j, 156 + 1550j,
                       686 + 572j, 570 + 1585j, 950 + 340j, 255 + 1121j, 1091 + 340j,
                       1990 + 1527j, 1665 + 789j, 1487 + 1856j, 1873 + 270j, 1246 + 785j,
                       1999 + 1945j, 1171 + 1314j])
    rotation = np.exp(1j * np.radians(.09))
    physical = source + (source.real >= 1024) * 52
    offset = (1 - rotation) * (1050 + 1014j) + 1.3 - 1.5j
    current = rotation * physical + offset - (source.real >= 1024) * 52
    return source, current


def _amplifiers(points, seed):
    rng = np.random.default_rng(seed)
    data = rng.standard_normal((2028, 2048), dtype=np.float32) * 3.
    for i, bias in enumerate((1030., 923., 1144., 1233.)):
        data[:, 512*i:512*(i+1)] += bias
    for point in points:
        x, y = round(point.real), round(point.imag)
        yy, xx = np.mgrid[y-12:y+13, x-12:x+13]
        data[y-12:y+13, x-12:x+13] += 2200 * np.exp(-((xx-point.real)**2 + (yy-point.imag)**2) / 8)
    return data


def test_short_shift_verifies_the_target_across_all_registration_paths(tmp_path):
    from app.comparison_diagnostics import diagnose
    from app.exotic_alignment import registration_pair, registration_reference
    from app.models import ComparisonDiagnosticsRequest
    from app.star_reference import reduction_coordinates

    before, after = _drifting_stars()
    source = registration_reference(_amplifiers(before, 1))
    current = _amplifiers(after, 2)
    snapshot = current.copy()
    first, last = _header(), {**_header(), "ROTATOR": 96.}
    target = [305, 1810]
    comparisons = [[115, 155], [1091, 340]]
    expected = np.column_stack((after.real, after.imag))[[0, 1, 9]]
    ordinary = Mock(side_effect=AssertionError("Unexpected registration fallback"))
    with patch.object(soi_registration, "_anchors", wraps=soi_registration._anchors) as reference:
        for _ in range(2):
            transform = register(ordinary, registration_pair([current, source]), "second", first, last,
                                 *target, comparisons)
            np.testing.assert_allclose(transform([target, *comparisons]), expected, atol=.05)
        reference.assert_called_once()
    np.testing.assert_array_equal(current, snapshot)
    assert not source.flags.writeable
    images = [(source, first), (current, last)]
    request = ComparisonDiagnosticsRequest(reference_file="first", revision="a" * 64,
                                           target=target, comparisons=comparisons)
    frames = [{"path": "first"}, {"path": "second", "width": 2048, "height": 2028}]
    with patch("app.comparison_diagnostics.read_identification_image", side_effect=images), \
            patch("app.alignment_reference.ReferenceAlignment.find", ordinary):
        measured = diagnose(tmp_path, request, frames, Event(), lambda *_: None)
    assert measured["alignment_failures"] == 0
    evidence = measured["points"][1]["registration"]
    assert evidence["method"] == soi_registration.METHOD and evidence["matched_anchors"] == 16
    assert evidence["anchor_rms_pixels"] < .05 and evidence["target_residual_pixels"] < .05
    selection = SimpleNamespace(reference_frame="first", target=target, comparisons=comparisons)
    with patch("app.color_camera.read_identification_image", side_effect=images), \
            patch("astroalign.find_transform", ordinary):
        details = {}
        location, other = reduction_coordinates(tmp_path, selection, frames[1], registration=details)
    assert details["method"] == soi_registration.METHOD
    np.testing.assert_allclose([location, *other], expected, atol=.05)
    ordinary.assert_not_called()


def test_dim_anchors_are_measured_before_using_the_rigid_fit():
    source, current = _drifting_stars()
    image = _amplifiers(source, 4)
    image.flags.writeable = False
    faint = _amplifiers([], 6)
    for i, point in enumerate(current):
        x, y = round(point.real), round(point.imag)
        yy, xx = np.mgrid[y-15:y+16, x-15:x+16]
        faint[y-15:y+16, x-15:x+16] += (90. if i == 0 else 9.) * np.exp(
            -((xx-point.real)**2 + (yy-point.imag)**2) / (2 * 2.75**2))
    original = faint.copy()
    target = [source[0].real, source[0].imag]
    initial = _header()
    assert soi_registration._short_shift(image, faint, source[0]) is None
    transform, evidence = mosaic_registration(image, faint, initial, {**initial, "ROTATOR": 156.}, target, [])
    assert evidence["faint_detection"] and evidence["matched_anchors"] >= 9
    assert evidence["target_residual_pixels"] < .5 and evidence["anchor_rms_pixels"] <= .5
    np.testing.assert_allclose(transform(target)[0], [current[0].real, current[0].imag], atol=.5)
    np.testing.assert_array_equal(original, faint)
    x, y = round(current[0].real), round(current[0].imag)
    faint[y-20:y+21, x-20:x+21] = 1030.
    for point in ([], [x], range(x-6, x+7)):
        faint[y, point] = 50000.
        assert mosaic_registration(image, faint, initial, initial, target, []) is None


def test_verified_affine_requires_distributed_stars_and_predicts_the_held_target():
    source, _ = _drifting_stars()
    source = np.r_[source, 340+1340j, 120+1770j, 590+1830j]
    current = source + 1.3 - .2j + .001j * (source.imag - 1014)
    target = [source[0].real, source[0].imag]
    assert _rigid(source[1:], current[1:], source[0], current[0]) is None
    transform, evidence = mosaic_registration(_amplifiers(source, 4), _amplifiers(current, 17),
                                              _header(), _header(), target, [])
    assert evidence["affine"] and evidence["matched_anchors"] >= 12
    assert evidence["anchor_rms_pixels"] < .05 and evidence["target_residual_pixels"] < .05
    np.testing.assert_allclose(transform(target)[0], [current[0].real, current[0].imag], atol=.05)
    affine = soi_registration._small_affine
    #hold back a second unseen star
    rng = np.random.default_rng(585)
    measured = current[2:] + .03 * (rng.standard_normal(len(source)-2) + 1j*rng.standard_normal(len(source)-2))
    recovered, _ = affine(source[2:], measured, source[0], current[0])
    np.testing.assert_allclose(recovered([source[1].real, source[1].imag])[0],
                               [current[1].real, current[1].imag], atol=.05)
    assert affine(source[1:], current[1:], source[0], current[0] + .7j) is None
    assert affine(source[1:12], current[1:12], source[0], current[0]) is None
    assert affine(source[1:], source[1:] * 1.002, source[0], source[0] * 1.002) is None
    contaminated = current.copy()
    contaminated[3] += 1.2j
    assert affine(source[1:], contaminated[1:], source[0], current[0]) is None
    assert affine(source[1:], current[1:], 2030+980j, 2031.3+979.76j) is None


def test_verified_short_shifts_skip_additional_measurements():
    source, current = _drifting_stars()
    first = _amplifiers(source, 1)
    last = _amplifiers(current, 2)
    with patch.object(soi_registration, "_faint_peak", side_effect=AssertionError), \
            patch.object(soi_registration, "_small_affine", side_effect=AssertionError):
        for angle in (None, 94., "invalid"):
            assert mosaic_registration(first, last, _header(), {**_header(), "ROTATOR": angle}, [305, 1810], [])


def test_blurred_rotated_stars_recover_only_with_independent_native_positions():
    source, current = fields(1j)
    first = _header()
    last = {**first, "ROTATOR": 334.}
    image = _amplifiers(source, 5)
    image.flags.writeable = False
    broad = _amplifiers([], 277)
    for i, point in enumerate(current):
        x, y = round(point.real), round(point.imag)
        yy, xx = np.mgrid[y-24:y+25, x-24:x+25]
        broad[y-24:y+25, x-24:x+25] += (7. if i else 1000.) * np.exp(
            -((xx-point.real)**2 + (yy-point.imag)**2) / 72.)
    snapshot = broad.copy()
    assert not len(soi_registration._leveled(broad))
    target = [source[0].real, source[0].imag]
    solution, evidence = mosaic_registration(image, broad, first, last, target, [])
    assert evidence["detection_binning"] == 4
    assert evidence["matched_anchors"] >= 9
    assert evidence["target_residual_pixels"] < .5 and evidence["anchor_rms_pixels"] <= .5
    np.testing.assert_allclose(solution(target)[0], [current[0].real, current[0].imag], atol=.5)
    np.testing.assert_array_equal(broad, snapshot)
    x, y = round(current[0].real), round(current[0].imag)
    broad[y-24:y+25, x-24:x+25] = np.median(broad[y-26:y+27, x-26:x+27])
    assert mosaic_registration(image, broad, first, last, target, []) is None


def test_noisy_turn_rejects_multiple_targets_aliases_and_disagreeing_scales():
    source, current = fields(1j)
    assert _quarter_turn(source, current, source[0], 1j, robust=True)
    duplicate = np.r_[current, current[0]]
    assert _quarter_turn(source, duplicate, source[0], 1j, robust=True) is None
    blended = current.copy()
    blended[0] += 1
    assert _quarter_turn(source, blended, source[0], 1j, robust=True) is None
    assert _quarter_turn(source, current[:9], source[0], 1j, robust=True) is None
    assert _quarter_turn(source, current[1:], source[0], 1j, robust=True) is None
    contaminated = current.copy()
    contaminated[1::2] += 1.4
    contaminated[2::2] -= 1.4
    assert _quarter_turn(source, contaminated, source[0], 1j, robust=True) is None
    with patch.object(soi_registration, "_reference", return_value=source), \
            patch.object(soi_registration, "_stars", side_effect=(current, current + 3., current)):
        assert soi_registration._broad_turn(None, None, source[0]) is None


def test_an_approximate_turn_still_requires_independent_measured_anchors():
    source, current = fields(1j)
    unrelated = np.random.default_rng(1)
    trial = np.r_[current[1:7], unrelated.uniform(0, 2048, 8) + 1j * unrelated.uniform(0, 2028, 8)]
    assert _quarter_turn(source, trial, source[0], 1j) is None
    image = _amplifiers(current, 101)
    transform = soi_registration._windowed_turn(source, trial, image, source[0], 1j)
    assert transform._soi_metrics["matched_anchors"] >= 9
    assert transform._soi_metrics["target_residual_pixels"] < .5
    np.testing.assert_allclose(transform([source[0].real, source[0].imag])[0],
                               [current[0].real, current[0].imag], atol=.05)
    for subset in (current[:9], current[1:], []):
        assert soi_registration._windowed_turn(source, trial, _amplifiers(subset, 101), source[0], 1j) is None


def test_failed_sep_extraction_does_not_change_reference_pixels():
    data = _amplifiers([], 222)
    original = data.copy()
    with patch("sep.extract", side_effect=Exception("internal pixel buffer full")):
        assert not len(soi_registration._leveled(data))
    np.testing.assert_array_equal(data, original)


def test_rigid_matches_reject_wrong_target_sparse_repeated_and_single_chip_stars():
    before, after = _drifting_stars()
    assert _rigid(before[1:], after[1:], before[0], after[0])
    assert _rigid(before[1:], after[1:], before[0], after[0] + .7) is None
    assert _rigid(before, after, before[0], after[0]) is None
    assert _rigid(before[1:9], after[1:9], before[0], after[0]) is None
    assert _rigid(before[1:12], after[1:12], before[0], after[0])
    assert _rigid(before[1:11], after[1:11], before[0], after[0]) is None
    assert _rigid(before[1:], after[1:] * 1.02, before[0], after[0]) is None
    duplicated = after.copy()
    duplicated[-1] = duplicated[-2]
    assert _rigid(before[1:], duplicated[1:], before[0], after[0]) is None
    unrelated = after.copy()
    unrelated[1::2] += 5j
    assert _rigid(before[1:], unrelated[1:], before[0], after[0]) is None


def test_different_sources_and_mutable_arrays_cannot_reuse_anchors():
    first = _header()
    source = np.broadcast_to(0., soi_registration.SHAPE)
    target = [305, 1810]
    with patch.object(soi_registration, "_short_shift", side_effect=AssertionError):
        for change in ({"NLROLE": "flat"}, {"TELESCOP": "Liverpool Telescope"}, {"NLLAYOUT": "soi-568"},
                       {"INSTRUME": "Y4KCam"}, {"CCDSUM": "1 1"}, {"NLHOST": "WASP-22"},
                       {"NLBAND": "R"}, {"EXPTIME": 30}, {"PIXSCALE": .289}):
            assert mosaic_registration(source, source, first, {**first, **change}, target, []) is None
        assert mosaic_registration(source, source[:513, :513], first, first, target, []) is None
    mutable = np.zeros((4, 4))
    detect = Mock(side_effect=lambda data: data[0, 0])
    assert soi_registration._reference(mutable, detect) == 0.
    mutable[0, 0] = 1
    assert soi_registration._reference(mutable, detect) == 1.
    assert detect.call_count == 2


def test_only_matching_targets_can_reuse_soi_diagnostics(tmp_path):
    from app.comparison_diagnostics import subset_result
    from app.comparison_stars import tracking_identity

    name = "science/noirlab-" + "a"*32 + ".fits.fz"
    tracking = tracking_identity(tmp_path, name, 2048, 2028)
    assert tracking["soi_tracking"] == soi_registration.METHOD
    assert "soi_tracking" not in tracking_identity(tmp_path, name, 2028, 2032)
    assert "soi_tracking" not in tracking_identity(tmp_path, "other.fits", 2048, 2028)
    original = {**tracking, "target": [305, 1810], "comparisons": [[115, 155]], "excluded_frames": []}
    saved = {"state": "succeeded", "request": original}
    assert subset_result(saved, {**original, "target": [305, 1800]}, []) is None
    assert subset_result(saved, {**original, "soi_tracking": "soi-detectors-v1"}, []) is None
    assert subset_result(saved, {**original, "soi_tracking": "stale"}, []) is None


@pytest.mark.parametrize("turn", [1j, -1j])
def test_both_directions_preserve_identity_across_detector_changes(turn):
    source, current = fields(turn)
    transform = _quarter_turn(source, current[::-1], source[0], turn)
    assert transform
    mapped = transform(np.column_stack((source.real, source.imag)))
    np.testing.assert_allclose(mapped[:, 0] + 1j * mapped[:, 1], current, atol=.001)
    assert _quarter_turn(source, current[1:], source[0], turn) is None
    assert _quarter_turn(source, current, source[1] + 10, turn) is None
    assert _quarter_turn(source, current[:8], source[0], turn) is None
    assert _quarter_turn(source, current, source[0], -turn) is None
    assert _quarter_turn(source, fields(turn, 0)[1], source[0], turn) is None
    shifted = current.copy()
    shifted[0] += 1
    assert _quarter_turn(source, shifted, source[0], turn) is None


def test_only_confirmed_rotated_mosaics_use_gap_registration():
    source, current = fields(1j)
    first = {"NLLAYOUT": "soi-568", "ROTATOR": 20}
    second = {**first, "ROTATOR": 280}
    images = np.broadcast_to(0., (2, 2028, 2048))
    native = Mock(return_value="native")
    args = (source[0].real, source[0].imag)
    with patch("app.soi_registration._stars", side_effect=AssertionError):
        for bad in (first, {}, {**second, "NLLAYOUT": "soi-563"}, {**second, "ROTATOR": None}):
            assert register(native, images, "current", first, bad, *args, []) == "native"
    with patch("app.soi_registration._stars", side_effect=[source, current]):
        assert register(native, images, "current", first, second, *args, [[700, 1014]]) == "native"
    for observed in (222., 181.):
        with patch("app.soi_registration._stars", side_effect=[source, current]):
            match = register(native, images, "current", first, {**second, "ROTATOR": observed}, *args, [])
            np.testing.assert_allclose(match(args)[0], [current[0].real, current[0].imag], atol=.001)
    with patch("app.soi_registration._stars", side_effect=[source, current]), \
            patch("app.soi_registration._quarter_turn", return_value=Mock()):
        assert register(native, images, "current", first, second, *args, []) == "native"

    def render(stars):
        rng = np.random.default_rng(114)
        data = rng.normal(500, 2, (2028, 2048)).astype(np.float32)
        for p in stars:
            x, y = round(p.real), round(p.imag)
            yy, xx = np.mgrid[y-10:y+11, x-10:x+11]
            data[y-10:y+11, x-10:x+11] += 2000*np.exp(-((xx-p.real)**2+(yy-p.imag)**2)/8)
        return data

    images = np.stack([render(current), render(source)])
    snapshot = images.copy()
    native.reset_mock()
    transform = register(native, images, "current", first, second, *args, [[source[1].real, source[1].imag]])
    native.assert_not_called()
    np.testing.assert_allclose(transform(args)[0], [current[0].real, current[0].imag], atol=.1)
    np.testing.assert_array_equal(images, snapshot)


def test_missing_comparisons_keep_verified_target_and_other_measurements():
    source, current = fields(1j)
    first = {"NLLAYOUT": "soi-568", "ROTATOR": 33.5678}
    last = {**first, "ROTATOR": 234.653}
    target = [source[0].real, source[0].imag]
    #gap, visible, then outside image
    comparisons = [[700., 1014.], [source[1].real, source[1].imag], [2040., 500.]]
    images = np.broadcast_to(0., (2, 2028, 2048))
    ordinary = Mock(side_effect=AssertionError("Unexpected fallback"))
    with patch("app.soi_registration._stars", side_effect=[source, current]):
        transform = register(ordinary, images, "late", first, last, *target, comparisons)
    assert np.isnan(transform(comparisons[0])).all()
    assert transform(comparisons[2])[0, 1] >= images.shape[1]

    source_code = Path(importlib.util.find_spec("exotic.exotic").origin)
    main = next(node for node in ast.parse(source_code.read_text()).body
                if isinstance(node, ast.FunctionDef) and node.name == "main")
    guard_reference_comparisons(main)
    registration = next(node for node in ast.walk(main) if isinstance(node, ast.Try)
                        and "wcs_hdr = search_wcs(fileName)" in ast.unparse(node.body[0]))
    code = compile(ast.fix_missing_locations(ast.Module(body=[registration], type_ignores=[])), str(source_code), "exec")
    psfs = {key: np.zeros((2, 7)) for key in ("target", "comp1", "comp2", "comp3")}
    called = []

    def fit(image, pos, index):
        called.append(index)
        assert np.isfinite(pos).all()
        return [*pos, 100., 1., 1., 0., 10.]

    context = dict(np=np, i=1, fileName="late", search_wcs=lambda _: SimpleNamespace(is_celestial=False),
                   imageData=images[0], firstImage=images[1], fit_centroid=fit, exotic_UIprevTPX=target[0],
                   exotic_UIprevTPY=target[1], transformation=lambda *_: transform,
                   exotic_infoDict={"comp_stars": comparisons}, psf_data=psfs)
    exec(code, context)
    assert called == [0, 2]
    np.testing.assert_allclose(psfs["target"][1, :2], [current[0].real, current[0].imag], atol=.001)
    np.testing.assert_allclose(psfs["comp2"][1, :2], [current[1].real, current[1].imag], atol=.001)
    for key in ("comp1", "comp3"):
        assert np.isnan(psfs[key][1]).all()
        assert not psfs[key][0].any()


def test_wrong_field_and_duplicate_target_keep_original_registration():
    source, current = fields(1j)
    rng = np.random.default_rng(31)
    wrong = rng.uniform(0., 2048., len(source)) + 1j * rng.uniform(0., 2028., len(source))
    assert _quarter_turn(source, wrong, source[0], 1j) is None
    assert _quarter_turn(source, np.r_[current, current[0]], source[0], 1j) is None
    assert _quarter_turn(np.r_[source, source[0]], current, source[0], 1j) is None
