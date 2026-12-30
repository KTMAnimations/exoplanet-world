from unittest.mock import Mock, patch

import numpy as np
import pytest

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
