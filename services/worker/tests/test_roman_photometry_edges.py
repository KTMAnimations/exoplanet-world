"""Refined WFI centroids near a corner can move to a new integer pixel."""

import os
from pathlib import Path

import numpy as np
import pytest

from app.roman.photometry_psf import Peaks, calibrate_psf, find_peaks, pixels
from test_roman_photometry import Detector


def frame():
    y, x = np.indices((27, 37))
    return Detector(
        1.0 + x + 100 * y,
        np.ones_like(x, dtype=float),
        np.zeros_like(x, dtype=np.uint32),
    )


@pytest.mark.parametrize(
    "center",
    [
        (2.49, 15.0),
        (34.51, 14.0),
        (5.0, 2.49),
        (5.0, 23.51),
        (0.4, 0.2),
        (36.0, 26.0),
        (2.5, 2.5),
        (33.499, 23.499),
    ],
)
def test_footprint_masks_both_ends_without_replicating_boundary(center):
    f = frame()
    xy = np.array([center, [15.2, 15.6]])
    dx, dy, data, error, dq = pixels(f, xy, 3, dq=True)
    x = np.rint(dx + xy[:, 0, None]).astype(int)
    y = np.rint(dy + xy[:, 1, None]).astype(int)
    inside = (x >= 0) & (y >= 0) & (x < 37) & (y < 27)
    np.testing.assert_array_equal(error[inside], 1.0)
    np.testing.assert_array_equal(data[inside], f.data[y[inside], x[inside]])
    np.testing.assert_array_equal(data[~inside], 0.0)
    assert np.isposinf(error[~inside]).all()
    np.testing.assert_array_equal(dq[~inside], 1)
    assert not f.dq.any() and (dq[inside] == 0).all()
    np.testing.assert_array_equal(pixels(f, xy, 3)[2], data)
    assert inside[1].all()


def test_incomplete_references_do_not_count_as_full_stars():
    f = frame()
    xy = np.array(
        [
            (2.49, 6.0),
            (33.5, 6.0),
            (11.0, 2.49),
            (19.0, 23.5),
            (10.0, 12.0),
            (25.0, 12.0),
        ]
    )
    peaks = Peaks(xy, np.full(len(xy), 1.0e4), np.full(len(xy), 100.0))
    psf = calibrate_psf(f, peaks)
    assert psf.provenance["model"] == "assumed_gaussian"
    assert psf.provenance["references"] == 2


def test_masked_sentinel_does_not_inherit_real_dq_or_pixel_values():
    f = frame()
    f.dq[0, 0] = 32
    xy = np.array([[0.01, 0.04]])
    _, _, data, error, dq = pixels(f, xy, 2, dq=True)
    assert dq[0, 0] == 1 and dq[0, 12] == 32
    assert data[0, 0] == data[0, 12] == 0 and np.isinf(error[0, 0])
    assert f.dq[0, 0] == 32


def test_optional_f213_rehearsal_frame():
    from app.roman.wfi import read_frame

    name = os.environ.get("ROMAN_TEST_F213_EDGE")
    if not name:
        pytest.skip("Supply the optional F213 detector-edge exposure.")
    path = Path(name)
    assert path.name == "r0105401002001003003_0002_wfi06_f213_cal.asdf"
    with read_frame(path, allow_recovered_jumps=True) as f:
        peaks = find_peaks(f)
        centers = np.floor(peaks.xy + 0.5)
        outside = (centers < 3) | (centers >= np.array(f.data.shape[::-1]) - 3)
        assert np.any(outside.any(axis=1) & (peaks.snr >= 25))
        response = calibrate_psf(f, peaks)
        assert response.provenance["references"] >= 3
