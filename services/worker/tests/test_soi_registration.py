import ast
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest

from app.exotic_fitting import guard_reference_comparisons
from app.soi_registration import _quarter_turn, register


def fields(turn, gap=52):
    rng = np.random.default_rng(1221)
    source = rng.uniform(120, 1890, 40) + 1j * rng.uniform(130, 1880, 40)
    origin = 1050 + 1014j
    physical = source + (source.real >= 1024) * gap
    destination = origin + turn * (physical - origin)
    keep = (np.abs(destination.real - 1050) > 60) & (np.abs(source.real - 1024) > 60)
    current = destination - (destination.real >= 1050) * gap
    return source[keep], current[keep]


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
