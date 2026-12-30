import numpy as np
import pytest

from app.soi_photometry import SHAPE, shared_dimming


HEADER = {"NLLAYOUT": "soi-563", "NLROLE": "science", "TELESCOP": "SOAR 4.1m",
          "INSTRUME": "SOI", "CCDSUM": "2 2", "PIXSCALE": .154}


def field():
    rng = np.random.default_rng(8719)
    data = np.zeros(SHAPE, dtype=np.float32)
    reference = {}
    v, u = np.mgrid[-26:27, -26:27]
    for label, x, y, peak in (("target", 1370, 802, 30000.), ("comp1", 1242, 521, 18000.),
                              ("comp2", 1781, 763, 12000.), ("comp3", 344, 235, 15000.)):
        reference[label] = np.array([[x, y, peak, 3., 3., 0., 200.]])
        values = 200. + rng.normal(0., 5., u.shape) + .05 * peak * np.exp(-((u - .6)**2 + (v + .4)**2) / 18)
        data[y-26:y+27, x-26:x+27] = values
    fitted = np.array([1370.6, 801.6, 1500., 3., 3., 0., 200.])
    return data, fitted, reference


def test_measurable_dimming_needs_two_independent_comparisons_on_one_detector():
    data, fitted, reference = field()
    before = data.copy()
    assert shared_dimming(data, HEADER, fitted, reference)
    assert np.array_equal(data, before)
    for key in ("comp1", "comp2"):
        other = {**reference, key: reference["comp2" if key == "comp1" else "comp1"]}
        assert not shared_dimming(data, HEADER, fitted, other)
    reference["comp1"][0, 2] *= 2.
    assert not shared_dimming(data, HEADER, fitted, reference)


def test_absent_displaced_and_single_pixel_targets_fail():
    data, fitted, reference = field()
    stamp = data[774:830, 1342:1398]
    stamp[:] = np.roll(stamp, 4, axis=1)
    assert not shared_dimming(data, HEADER, fitted, reference)
    stamp[:] = np.random.default_rng(4).normal(200., 4., stamp.shape)
    assert not shared_dimming(data, HEADER, fitted, reference)
    data[802, 1371] = 1700.
    assert not shared_dimming(data, HEADER, fitted, reference)
    stamp[:] = np.nan
    assert not shared_dimming(data, HEADER, fitted, reference)


@pytest.mark.parametrize("index,value", [(0, 1373.), (2, 100.), (2, np.nan), (3, 1.), (4, 6.)])
def test_implausible_measurements_still_fail(index, value):
    data, fitted, reference = field()
    fitted[index] = value
    assert not shared_dimming(data, HEADER, fitted, reference)


def test_other_setups_and_unmeasured_stars_fail():
    data, fitted, reference = field()
    for change in ({"NLLAYOUT": "unknown"}, {"NLROLE": "flat"}, {"INSTRUME": "CCD"}, {"CCDSUM": "1 1"}):
        assert not shared_dimming(data, {**HEADER, **change}, fitted, reference)
    assert not shared_dimming(data[:-1], HEADER, fitted, reference)
    assert not shared_dimming(data, HEADER, fitted, {})
    reference["comp2"][0, 2] = np.nan
    assert not shared_dimming(data, HEADER, fitted, reference)
