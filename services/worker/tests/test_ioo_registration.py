import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest

from app.comparison_diagnostics import diagnose, subset_result
from app.comparison_stars import tracking_identity
from app.exotic_alignment import registration_pair, registration_reference
from app.ioo_registration import METHOD, SHAPE, _anchors, _rigid, _same_run, registration
from app.soi_registration import register


IOO = json.loads((Path(__file__).parent / "fixtures/ioo-z-header.json").read_text())["header"]
FIRST = {**IOO, "WCS_ERR": 0, "WCSMATCH": 11, "WCSNREF": 13, "WROTSKY": 270., "ROTSKYPA": -90.,
         "SEEING": 999., "L1SEEING": 999., "L1SEESEC": 999.}
CURRENT = {**FIRST, "WROTSKY": 269.9999, "ROTSKYPA": -89.99, "WCSMATCH": 28, "WCSNREF": 31,
           "SEEING": 9., "L1SEEING": 9., "L1SEESEC": 2.73}
ANCHORS = np.array([[x, y] for x in (280., 772., 1320., 1830.) for y in (194., 583., 1222., 1845.)])
TARGET = np.array([1031., 1002.])
OFFSET = np.array([1.3, 4.2])


def shift(points, angle=.01):
    sine, cosine = np.sin(np.deg2rad(angle)), np.cos(np.deg2rad(angle))
    return (points - TARGET) @ [[cosine, sine], [-sine, cosine]] + TARGET + OFFSET


def render(points):
    image = np.random.default_rng(234).normal(1000, 10, SHAPE).astype("f4")
    for x, y in points:
        row, col = slice(round(y) - 22, round(y) + 23), slice(round(x) - 22, round(x) + 23)
        yy, xx = np.mgrid[row, col]
        image[row, col] += 2500 * np.exp(-.5 * (((xx - x) / 3.5) ** 2 + ((yy - y) / 4.) ** 2))
    return image


@pytest.fixture(scope="module")
def frames():
    sources = np.vstack([ANCHORS, TARGET])
    return registration_reference(render(sources)), render(shift(sources))


def test_unambiguous_widely_spaced_stars_and_separate_target_required():
    measured = shift(TARGET)
    current = shift(ANCHORS)
    transform, stats = _rigid(ANCHORS, current, TARGET, measured)
    assert stats["matched_anchors"] == 16
    np.testing.assert_allclose(transform(ANCHORS), current, atol=1e-7)
    assert _rigid(ANCHORS[:9], current[:9], TARGET, measured) is None
    assert _rigid(ANCHORS, current, TARGET, measured + 1.) is None
    assert _rigid(ANCHORS, current, ANCHORS[2], current[2]) is None
    assert _rigid(ANCHORS, shift(ANCHORS, .06), TARGET, measured) is None
    for side in (0, 1):
        pairs = [ANCHORS.copy(), current.copy()]
        pairs[side][0] = pairs[side][1]
        assert _rigid(*pairs, TARGET, measured) is None
    clustered = ANCHORS * .4
    assert _rigid(clustered, shift(clustered), TARGET, measured) is None
    line = np.column_stack([np.arange(12) * 130., np.arange(12) * 130. + 30.])
    assert _rigid(line, shift(line), TARGET, measured) is None
    inconsistent = current.copy()
    inconsistent[::2] += [0., 1.5]
    assert _rigid(ANCHORS, inconsistent, TARGET, measured) is None


def test_requires_calibrated_same_sequence_and_unusual_reference():
    assert _same_run(FIRST, CURRENT)
    for key in ("SEEING", "L1SEEING", "L1SEESEC"):
        assert not _same_run({**FIRST, key: 9.}, CURRENT)
    for key, value in (("PROPID", "other"), ("GROUPID", "different"), ("RUNNUM", 9999), ("FILTER1", "SDSS-R"),
                       ("EXPTIME", 71.), ("INSTRUME", "RISE"), ("TELESCOP", "Other"), ("WROTSKY", 271.),
                       ("ROTSKYPA", -89.), ("WCSMATCH", 4), ("WCSNREF", 25), ("WCS_ERR", 1), ("CCDXBIN", 1)):
        assert not _same_run(FIRST, {**CURRENT, key: value})
    assert not _same_run(FIRST, FIRST)


def test_exotic_uses_verified_registration_and_falls_back_on_any_mismatch(frames):
    source, current = frames
    ordinary = Mock(return_value="default")
    pair = registration_pair([current, source])
    with patch("app.ioo_registration._anchors", wraps=_anchors) as detect:
        for _ in range(2):
            transform = register(ordinary, pair, "current", FIRST, CURRENT, *TARGET, ANCHORS[:2])
            np.testing.assert_allclose(transform(ANCHORS), shift(ANCHORS), atol=.05)
        assert detect.call_count == 1
    ordinary.assert_not_called()
    for changed in ({**CURRENT, "L1STATFL": 0}, {**CURRENT, "RUNNUM": -1}, {**CURRENT, "WCS_ERR": 1}):
        assert register(ordinary, pair, "current", FIRST, changed, *TARGET, ANCHORS[:2]) == "default"
    assert register(ordinary, pair, "current", FIRST, CURRENT, *[1029, 979], ANCHORS[:2]) == "default"
    assert ordinary.call_count == 4
    with patch("app.ioo_registration._reference", side_effect=MemoryError):
        assert registration(source, current, FIRST, CURRENT, TARGET) is None
    spikes = np.zeros_like(current)
    for x, y in np.rint(shift(np.vstack([ANCHORS, TARGET]))).astype(int):
        spikes[y, x] = 5000.
    assert registration(source, spikes, FIRST, CURRENT, TARGET) is None


def test_diagnostics_keeps_ordinary_fallback_and_raw_saturation_checks(tmp_path, frames):
    source, current = frames
    request = SimpleNamespace(reference_file="source", target=TARGET, comparisons=ANCHORS[:2])
    images = {"source": (source, FIRST), "tracked": (current, {**CURRENT, "SATURATE": 1500.}),
              "other": (current, {**CURRENT, "GROUPID": "other"})}
    with patch("app.comparison_diagnostics.read_identification_image", side_effect=lambda file: images[file.name]), \
            patch("app.alignment_reference.ReferenceAlignment.find", return_value=(shift, None)) as fallback:
        result = diagnose(tmp_path, request, [{"path": name} for name in images], Event(), lambda *_: None)
    assert fallback.call_count == 1
    assert result["alignment_failures"] == 0
    first, tracked, other = result["points"]
    assert "registration" not in first and "registration" not in other
    assert tracked["registration"]["method"] == METHOD
    assert all(star["saturated"] for star in tracked["stars"])
    assert all(star["saturated"] is None for star in other["stars"])
    json.dumps(result, allow_nan=False)


def test_ioo_diagnostic_cache_tracks_verification_method_and_target(tmp_path):
    with patch("app.inspector._image_header", return_value=FIRST):
        assert tracking_identity(tmp_path, "source", 2048, 2056) == {"ioo_tracking": METHOD}
    with patch("app.inspector._image_header", return_value=CURRENT):
        assert tracking_identity(tmp_path, "source", 2048, 2056) == {}
    legacy = {"target": [1029, 979], "comparisons": [[200, 180]], "excluded_frames": []}
    current = {**legacy, "ioo_tracking": METHOD}
    assert subset_result({"request": legacy}, current, []) is None
    assert subset_result({"request": current}, {**current, "target": TARGET.tolist()}, []) is None
