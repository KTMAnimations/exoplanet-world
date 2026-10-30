from threading import Event
from unittest.mock import patch

import numpy as np
import pytest
from astropy.wcs import WCS

from app.guided_astrometry import NoGuidedSolution, solve


def field(mirrored=False):
    rng = np.random.default_rng(734)
    height, width = 500, 650
    wcs = WCS(naxis=2)
    wcs.wcs.crpix = [(width+1)/2, (height+1)/2]
    wcs.wcs.crval = [82.1, 24.3]
    angle = np.deg2rad(37)
    wcs.wcs.cd = 1.3/3600*np.array([[-np.cos(angle), np.sin(angle)], [np.sin(angle), np.cos(angle)]])
    if mirrored:
        wcs.wcs.cd[:, 0] *= -1
    wcs.wcs.ctype = ['RA---TAN', 'DEC--TAN']
    points = rng.uniform([30, 30], [width-30, height-30], (35, 2))
    yy, xx = np.mgrid[:height, :width]
    image = rng.normal(100, 2, (height, width))
    for index, (x, y) in enumerate(points):
        image += (1800-index*30)*np.exp(-((xx-x)**2+(yy-y)**2)/(2*1.4**2))
    coordinates = wcs.pixel_to_world(points[:, 0], points[:, 1])
    catalog = [{'ra': ra, 'dec': dec, 'phot_g_mean_mag': 10+index/10} for index, (ra, dec) in enumerate(zip(coordinates.ra.deg, coordinates.dec.deg))]
    # No WCS is supplied: pointing and scale alone cannot pass the assertions.
    header = {'PIXSCALE': 1.3}
    hints = {'center_ra': 82.1, 'center_dec': 24.3, 'scale_est': 1.3}
    return image, header, hints, catalog, points, coordinates


@pytest.mark.parametrize('mirrored', [False, True])
def test_solves_rotated_and_mirrored_image_without_modifying_pixels(mirrored):
    image, header, hints, catalog, points, coordinates = field(mirrored)
    original = image.copy()
    with patch('app.comparison_stars.query_gaia', side_effect=AssertionError('fixture must not use network')):
        progress = []
        result, metrics = solve(image, header, '', hints=hints, catalog=catalog, progress=progress.append)
        unchanged, unchanged_metrics = solve(image, header, '', hints=hints, catalog=catalog)
    assert result.tostring() == unchanged.tostring()
    assert metrics == unchanged_metrics
    assert progress[0] == 'Detecting reference stars…'
    assert any('Verifying' in message for message in progress)
    assert progress[-1].startswith('Verified solution:')
    predicted = np.column_stack(WCS(result).world_to_pixel(coordinates))
    assert np.max(np.linalg.norm(predicted-points, axis=1)) < .03
    assert metrics['matched_stars'] >= 25
    assert metrics['validation_stars'] >= 8
    assert metrics['validation_rms_pixels'] < .03
    np.testing.assert_array_equal(image, original)


def test_rejects_wrong_field_without_trusting_pointing_or_scale():
    image, header, hints, catalog, *_ = field()
    rng = np.random.default_rng(112)
    for row in catalog:
        row['ra'], row['dec'] = 82.1+rng.uniform(-.1, .1), 24.3+rng.uniform(-.1, .1)
    with pytest.raises(NoGuidedSolution):
        solve(image, header, '', hints=hints, catalog=catalog)


def test_microobservatory_timezone_timestamps_do_not_prevent_guided_solving():
    image, header, hints, catalog, points, coordinates = field()
    header.update({'DATE-OBS': '2026-10-22T00:48:32.511-0700',
                   'UT-OBS': '2026-10-22T07:48:32.511-0000'})
    result, metrics = solve(image, header, '', hints=hints, catalog=catalog)
    predicted = np.column_stack(WCS(result).world_to_pixel(coordinates))
    assert np.max(np.linalg.norm(predicted-points, axis=1)) < .03
    assert metrics['matched_stars'] >= 25


def test_empty_image_never_queries_catalog_and_cancellation_is_preserved():
    with patch('app.comparison_stars.query_gaia', side_effect=AssertionError('no stars must fail before network')):
        with pytest.raises(NoGuidedSolution, match='Too few detected'):
            solve(np.ones((100, 100)), {'PIXSCALE': 1}, '', hints={'scale_est': 1})
    image, header, hints, catalog, *_ = field()
    event = Event(); event.set()
    with pytest.raises(InterruptedError):
        solve(image, header, '', event, hints=hints, catalog=catalog)
