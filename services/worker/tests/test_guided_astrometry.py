from threading import Event
from unittest.mock import patch

import numpy as np
import pytest
from astropy.wcs import WCS

from app.astrometry import project_chart
from app.guided_astrometry import (NoGuidedSolution, _catalog_transform, _no_triangle_consensus, _soi_candidates,
                                   _soi_field, _soi_pair, solve)


def test_screen_checks_all_original_seeds_on_unrelated_fields():
    import astroalign
    rng = np.random.default_rng(821)
    for scale, offset in ((1., 0.), (15., 40000.), (.1, -6000.)):
        source, dest = rng.uniform(0., 1600., (2, 40, 2))
        model = astroalign._MatchTransform(source, dest * scale + offset)
        matches = rng.integers(0, 40, size=(200, 3, 2))
        assert _no_triangle_consensus(matches, model, 2, 10)
        for i in range(len(matches)):
            estimate = model.fit(matches[i:i+1])
            assert (model.get_error(matches, estimate) < 2).sum() < 10
        assert not _no_triangle_consensus(matches, model, 3, 10)
        assert not _no_triangle_consensus(matches[:50], model, 2, 10)
        assert not _no_triangle_consensus(matches, model, 2, 5)
        matches[0, :, 0] = 0
        assert not _no_triangle_consensus(matches, model, 2, 10)


def test_a_single_viable_seed_retains_the_full_fit_and_original_tolerance():
    import astroalign
    rng = np.random.default_rng(43793)
    stars = rng.uniform(0., 2000., (60, 2))
    for scale in (.04, .5, 1., 11.):
        for angle in (0., 1.3, np.pi, 4.8):
            a, b = scale * np.cos(angle), scale * np.sin(angle)
            points = stars @ np.array([[a, b], [-b, a]]) + [24560., -12039.]
            points[3:, 1] += 1.999999
            model = astroalign._MatchTransform(stars, points)
            pairs = rng.integers(0, 60, size=(200, 3, 2))
            selected = rng.choice(200, 11, replace=False)
            pairs[selected] = np.arange(33).reshape((11, 3, 1))
            fit = model.fit(pairs[selected[:1]])
            assert (model.get_error(pairs, fit) < 2.).sum() >= 11
            assert not _no_triangle_consensus(pairs, model, 2, 10)


def test_only_verified_unsupported_triangle_sets_skip_random_sampling():
    import astroalign
    rng = np.random.default_rng(51182)
    source, unrelated = rng.uniform(0., 1600., (2, 50, 2))
    original = astroalign._ransac
    with patch.object(astroalign, "_ransac", wraps=original) as sample:
        with pytest.raises(astroalign.MaxIterError):
            _catalog_transform(source, unrelated)
        sample.assert_not_called()
        _, (detected, matched) = _catalog_transform(source, source + [4., -8.])
        assert len(detected) == len(source)
        np.testing.assert_array_equal(matched, detected + [4., -8.])
        assert sample.call_count == 1
        with patch.object(astroalign, "__version__", "future"):
            _catalog_transform(source, source)
        assert sample.call_count == 2
    assert astroalign._ransac is original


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
    #no wcs so pointing alone fails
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


@pytest.mark.parametrize("side,offset", [("LEFT", 0), ("RIGHT", 1024)])
def test_soi_solves_only_the_detector_containing_the_pointing(side, offset):
    initial = WCS(naxis=2)
    initial.wcs.crpix = [1024.5, 1014.5]
    initial.wcs.crval = [359.35, -41.27]
    initial.wcs.cdelt = [-.154/3600, .154/3600]
    initial.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    field = initial.deepcopy()
    field.wcs.crpix = [offset + 300, 1800]
    field.wcs.cdelt[0] *= -1
    rng = np.random.default_rng(230)
    points = rng.uniform([50, 50], [970, 1970], (16, 2)) + [offset, 0]
    opposite = rng.uniform([50, 50], [970, 1970], (15, 2)) + [1024-offset, 0]
    #sky positions include the physical gap
    coordinates = field.pixel_to_world(*np.vstack([points, opposite + [50 if not offset else -50, 0]]).T)
    wcs, metrics = _soi_field(np.vstack([points, opposite]), coordinates, initial, 2048, 2028, Event(), lambda _: None)
    saved = WCS(wcs.to_header()).celestial
    assert saved.wcs.name == "SOI-" + side
    assert metrics["matched_stars"] == len(points)
    assert metrics["validation_rms_pixels"] < .01
    markers = project_chart(saved, dict(ra=359.35, dec=-41.27, photometry=[
        dict(ra=coordinates[-1].ra.deg, dec=coordinates[-1].dec.deg, label="other")]), 2048, 2028)
    assert [marker["label"] for marker in markers] == ["Target"]
    np.testing.assert_allclose(markers[0]["pixel"], [offset + 299, 1799], atol=.01)
    with pytest.raises(NoGuidedSolution):
        _soi_field(np.vstack([points[:11], opposite]), coordinates, initial, 2048, 2028, Event(), lambda _: None)


@pytest.mark.parametrize("side,offset", [("LEFT", 0), ("RIGHT", 1024)])
def test_sparse_detectors_require_independent_matches_and_consistent_geometry(side, offset):
    initial = WCS(naxis=2)
    initial.wcs.crpix = [1024.5, 1014.5]
    initial.wcs.crval = [359.35, -41.27]
    initial.wcs.cdelt = [-.154/3600, .154/3600]
    initial.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    field = initial.deepcopy()
    field.wcs.crpix = [offset + 300, 1700]
    field.wcs.pc = [[.8, .6], [.6, -.8]]
    points = np.array([[71, 112], [863, 1400], [370, 915], [156, 1800],
                       [686, 572], [570, 1585], [950, 340], [255, 1121]], dtype=float)
    other = np.array([[1091, 340], [1990, 1527], [1665, 789], [1487, 1856],
                      [1873, 270], [1246, 785], [1999, 1945], [1171, 1314]], dtype=float)
    pixels = np.vstack((points, other))

    def paired(gap):
        sky = field.pixel_to_world(*np.vstack((points, other + [gap, 0])).T)
        return _soi_pair(pixels, sky, initial, 2048, 2028, Event(), lambda _: None)

    wcs, metrics = paired(53)
    saved = WCS(wcs.to_header()).celestial
    assert saved.wcs.name == "SOI-" + side
    assert metrics["matched_stars"] == 16 and metrics["validation_stars"] == 4
    assert metrics["validation_max_pixels"] < .01
    expected = field.pixel_to_world(*((other + [53, 0]) if offset else points).T)
    np.testing.assert_allclose(np.column_stack(saved.world_to_pixel(expected)), other if offset else points, atol=.01)
    sky = field.pixel_to_world(*np.vstack((points, other + [53, 0])).T)
    passes = []

    def detect(threshold):
        passes.append(threshold)
        return pixels[:-3] if threshold == 3 else pixels[:-2]

    recovered, checks = _soi_candidates(pixels[4:], detect, sky, initial, 2048, 2028, Event(), lambda _: None)
    assert passes == [3., 2.5]
    assert recovered.wcs.name == saved.wcs.name
    assert checks["matched_stars"] == len(pixels)
    #duplicates cannot corroborate sparse detectors
    with pytest.raises(NoGuidedSolution):
        _soi_candidates(pixels[:-2] + .1, detect, sky, initial, 2048, 2028, Event(), lambda _: None)
    event = Event()
    event.set()
    with pytest.raises(InterruptedError):
        _soi_candidates(pixels, detect, sky, initial, 2048, 2028, event, lambda _: None)
    for gap in (0, -53, 300):
        with pytest.raises(NoGuidedSolution):
            paired(gap)
    other[2] += [1.4, 0]
    with pytest.raises(NoGuidedSolution):
        paired(53)


def test_soi_cross_pass_requires_two_consistent_independent_detectors():
    initial = WCS(naxis=2)
    initial.wcs.crpix = [1024.5, 1014.5]
    initial.wcs.crval = [52.82, -23.82]
    initial.wcs.cdelt = [-.154 / 3600, .154 / 3600]
    initial.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    field = initial.deepcopy()
    field.wcs.crpix = [1912., 231.]
    angle = np.radians(20.)
    field.wcs.pc = [[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]]
    rng = np.random.default_rng(507)
    left = rng.uniform([50, 50], [970, 1970], (9, 2))
    right = rng.uniform([1080, 50], [2000, 1970], (8, 2))
    right_pass = np.vstack((left[:6], right))
    left_pass = np.vstack((left, right[:6]))

    def pair(refined, gap=53., event=None):
        sky = field.pixel_to_world(*np.vstack((left, right + [gap, 0])).T)
        return _soi_candidates(right_pass, lambda _: right_pass, sky, initial, 2048, 2028,
                               event or Event(), lambda _: None, refined=refined)

    wcs, metrics = pair([left_pass])
    assert wcs.wcs.name == "SOI-RIGHT"
    assert metrics["matched_stars"] == 17 and metrics["validation_stars"] == 5
    assert metrics["validation_max_pixels"] < .01
    np.testing.assert_allclose(wcs.wcs.crpix, [1859., 231.], atol=.01)
    #reject repeated evidence from one chip
    with pytest.raises(NoGuidedSolution):
        pair([right_pass, right_pass])
    with pytest.raises(NoGuidedSolution):
        pair([left_pass], gap=10.)
    #conflicting detector positions cannot be combined
    with pytest.raises(NoGuidedSolution):
        pair([left_pass, right_pass + [4., 0.]])
    with pytest.raises(NoGuidedSolution):
        pair([np.vstack((left, right - [100., 0.])), left_pass])
    invalid = left_pass.copy()
    invalid[2, 0] += 1.6
    with pytest.raises(NoGuidedSolution):
        pair([invalid])
    event = Event()

    def cancelled():
        yield left_pass
        event.set()

    with pytest.raises(InterruptedError):
        pair(cancelled(), event=event)


def _sparse_pair():
    initial = WCS(naxis=2)
    initial.wcs.crpix = [1024.5, 1014.5]
    initial.wcs.crval = [359.35, -41.27]
    initial.wcs.cdelt = [-.154 / 3600, .154 / 3600]
    initial.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    field = initial.deepcopy()
    field.wcs.crpix = [300., 1700.]
    left = np.array([[71, 112], [863, 1400], [370, 915], [156, 1800], [686, 572],
                     [570, 1585], [950, 340], [255, 1121], [265, 1132]], dtype=float)
    right = np.array([[1091, 340], [1990, 1527], [1665, 789], [1487, 1856],
                      [1873, 270], [1246, 785], [1999, 1945], [1171, 1314]], dtype=float)
    image = np.random.default_rng(405).normal(0, 1, (2028, 2048))
    yy, xx = np.mgrid[-15:16, -15:16]
    for i, (x, y) in enumerate(np.vstack((left, right)).astype(int)):
        flux = 40 - i if i % 9 < 4 else 2.4
        image[y - 15:y + 16, x - 15:x + 16] += flux * np.exp(-(xx**2 + yy**2) / 14.)
    sky = field.pixel_to_world(*np.vstack((left, right + [53., 0])).T)
    return image, initial, sky


def test_sparse_soi_uses_unfiltered_centroids_and_rejects_wrong_fields():
    image, initial, sky = _sparse_pair()
    original = image.copy()
    header = {"NLLAYOUT": "soi-563", "PIXSCALE": .154}
    hints = dict(center_ra=initial.wcs.crval[0], center_dec=initial.wcs.crval[1])
    catalog = [dict(ra=star.ra.deg, dec=star.dec.deg, phot_g_mean_mag=12 + i / 4) for i, star in enumerate(sky)]
    result, metrics = solve(image, header, "", hints=hints, catalog=catalog)
    assert result["WCSNAME"] == "SOI-LEFT"
    assert metrics["matched_stars"] >= 14 and metrics["validation_stars"] >= 4
    assert metrics["validation_rms_pixels"] <= .5 and metrics["validation_max_pixels"] <= 1.
    np.testing.assert_allclose(WCS(result).wcs.crpix, [300., 1700.], atol=1.)
    np.testing.assert_array_equal(image, original)
    shuffled = [dict(row, dec=other["dec"]) for row, other in zip(catalog, reversed(catalog))]
    with pytest.raises(NoGuidedSolution):
        solve(image, header, "", hints=hints, catalog=shuffled)
    with pytest.raises(NoGuidedSolution):
        solve(image, header, "", hints=hints, catalog=[catalog[0]] * len(catalog))
    event = Event()
    event.set()
    with pytest.raises(InterruptedError):
        solve(image, header, "", event, hints=hints, catalog=catalog)


def test_crowded_soi_retains_both_detectors_and_checks_all_target_neighbors():
    image, initial, sky = _sparse_pair()
    header = {"NLLAYOUT": "soi-567", "PIXSCALE": .154}
    initial.wcs.crpix = [300., 1700.]
    center = initial.pixel_to_world(900, 1014)
    hints = dict(center_ra=center.ra.deg, center_dec=center.dec.deg)
    nearby = [dict(ra=star.ra.deg, dec=star.dec.deg, phot_g_mean_mag=12 + i / 4) for i, star in enumerate(sky)]
    rng = np.random.default_rng(280)
    distant = [dict(ra=center.ra.deg + rng.uniform(-.04, .04), dec=center.dec.deg + rng.uniform(.1, .13),
                    phot_g_mean_mag=10.) for _ in range(200)]
    target = (sky[9].ra.deg, sky[9].dec.deg)
    with patch("app.comparison_stars.query_gaia", return_value=distant + nearby) as query:
        result, metrics = solve(image, header, "", hints=hints, soi_target=target)
    query.assert_called_once()
    assert result["WCSNAME"] == "SOI-RIGHT"
    assert metrics["matched_stars"] >= 14 and metrics["validation_max_pixels"] <= 1.
    np.testing.assert_allclose(WCS(result).all_world2pix([target], 0)[0], [1091, 340], atol=1.)
    with pytest.raises(NoGuidedSolution, match="unique Gaia counterpart"):
        solve(image, header, "", hints=hints, soi_target=target, catalog=distant + nearby + [nearby[9]])


def test_soi_pointing_in_gap_requires_a_visible_unique_host_and_both_detectors():
    _, field, sky = _sparse_pair()
    field.wcs.crpix = [300., 1700.]
    center = field.pixel_to_world(1050, 1014)
    hints = dict(center_ra=center.ra.deg, center_dec=center.dec.deg)
    header = {"NLLAYOUT": "soi-567", "PIXSCALE": .154}
    entries = [dict(ra=star.ra.deg, dec=star.dec.deg, phot_g_mean_mag=12 + i / 4) for i, star in enumerate(sky)]
    image = np.random.default_rng(98).normal(0, 1, (2028, 2048))
    yy, xx = np.mgrid[-12:13, -12:13]
    for i, (x, y) in enumerate(np.rint(np.column_stack(field.world_to_pixel(sky))).astype(int)):
        x -= 53 if i >= 9 else 0
        image[y-12:y+13, x-12:x+13] += (2000 - 50 * i) * np.exp(-(xx**2 + yy**2) / 12.)

    host = (sky[11].ra.deg, sky[11].dec.deg)
    with patch("app.archive_host_positions.position", return_value=host) as saved, \
            patch("app.catalog_targets.resolve_planet_coordinates") as lookup:
        result, metrics = solve(image, header, "K2-33 b", hints=hints, catalog=entries)
        saved.assert_called_once_with("k233")
        lookup.assert_not_called()
        assert result["WCSNAME"] == "SOI-RIGHT"
        assert metrics["matched_stars"] >= 14 and metrics["validation_max_pixels"] <= 1.
        np.testing.assert_allclose(WCS(result).all_world2pix([host], 0)[0], [1665, 789], atol=.1)
        for incomplete in (entries + [entries[11]], entries[4:]):
            with pytest.raises(NoGuidedSolution):
                solve(image, header, "K2-33 b", hints=hints, catalog=incomplete)
        blended = image.copy()
        blended[789, 1660] += 2500
        with pytest.raises(NoGuidedSolution):
            solve(blended, header, "K2-33 b", hints=hints, catalog=entries)

    with patch("app.archive_host_positions.position", return_value=None), \
            patch("app.comparison_stars.query_gaia", return_value=entries) as gaia, \
            patch("app.catalog_targets.resolve_planet_coordinates", return_value=dict(ra=host[0], dec=host[1])) as lookup:
        assert solve(image, header, "K2-33 b", hints=hints)[0]["WCSNAME"] == "SOI-RIGHT"
        lookup.assert_called_once_with("K2-33 b")
        gaia.assert_called_once()
        lookup.side_effect = TimeoutError
        with pytest.raises(NoGuidedSolution):
            solve(image, header, "K2-33 b", hints=hints)


def test_tek_window_recovers_stars_beyond_the_brightest_catalog_entries():
    data, _, hints, _, points, _ = field()
    image = np.random.default_rng(82).normal(100., 2., (1024, 1024))
    image[262:762, 187:837] = data
    expected = points + [187., 262.]
    initial = WCS(naxis=2)
    initial.wcs.crpix = [512.5, 512.5]
    initial.wcs.crval = [hints["center_ra"], hints["center_dec"]]
    initial.wcs.cdelt = [-.401 / 3600, .401 / 3600]
    initial.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    stars = initial.pixel_to_world(*expected.T)
    catalog = [dict(ra=star.ra.deg, dec=star.dec.deg, phot_g_mean_mag=12 + i / 10) for i, star in enumerate(stars)]
    rng = np.random.default_rng(446)
    distant = [dict(ra=82.1 + rng.uniform(-.04, .04), dec=24.3 + rng.uniform(.087, .104),
                    phot_g_mean_mag=9.) for _ in range(100)]
    header = {"NLLAYOUT": "ct09m-window11", "PIXSCALE": .401}
    with patch("app.comparison_stars.query_gaia", return_value=distant + catalog) as query:
        result, metrics = solve(image, header, "", hints=hints)
    query.assert_called_once()
    assert metrics["matched_stars"] >= 25 and metrics["validation_rms_pixels"] < .03
    np.testing.assert_allclose(np.column_stack(WCS(result).world_to_pixel(stars)), expected, atol=.04)


@pytest.mark.parametrize(("layout", "width"), [("ct09m-dual", 1024), ("ct09m-upper", 2046)])
def test_tek_split_windows_use_deep_catalog_and_check_original_centroids(layout, width):
    rng = np.random.default_rng(928)
    initial = WCS(naxis=2)
    initial.wcs.crpix = [(width + 1) / 2, 512.]
    initial.wcs.crval = [310.1, -31.2]
    initial.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    initial.wcs.cdelt = [-.401 / 3600, .401 / 3600]
    points = rng.uniform([26, 26], [width - 26, 997], (30, 2))
    stars = initial.pixel_to_world(*points.T)
    catalog = [dict(ra=p.ra.deg, dec=p.dec.deg, phot_g_mean_mag=16 + i / 10) for i, p in enumerate(stars)]
    image = rng.normal(500, 1, (1023, width))
    yy, xx = np.mgrid[-12:13, -12:13]
    for i, (x, y) in enumerate(points):
        ix, iy = round(x), round(y)
        flux = 40 if i < 6 or layout == "ct09m-upper" else 4
        image[iy-12:iy+13, ix-12:ix+13] += flux * np.exp(-((xx+ix-x)**2 + (yy+iy-y)**2) / 7.)
    original = image.copy()
    hints = dict(center_ra=310.1, center_dec=-31.2)
    with patch("app.comparison_stars.query_gaia", return_value=catalog) as query:
        result, metrics = solve(image, {"NLLAYOUT": layout, "PIXSCALE": .401}, "", hints=hints)
    assert query.call_args.kwargs == {"deep": True}
    assert metrics["matched_stars"] >= 12 and metrics["validation_rms_pixels"] <= .5
    assert np.linalg.norm(np.column_stack(WCS(result).world_to_pixel(stars)) - points, axis=1).max() < 1
    np.testing.assert_array_equal(image, original)
    if layout == "ct09m-dual":
        with pytest.raises(NoGuidedSolution):
            solve(image, {"PIXSCALE": .401}, "", hints=hints, catalog=catalog)


def test_binned_rise_resolves_faint_defocused_stars_without_trusting_headers():
    rng = np.random.default_rng(571)
    reference = WCS(naxis=2)
    reference.wcs.crpix = [257, 257]
    reference.wcs.crval = [175.54, 26.73]
    reference.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    reference.wcs.cdelt = [-1.0752 / 3600, 1.0752 / 3600]
    points = rng.uniform(24, 489, (26, 2))
    sky = reference.pixel_to_world(*points.T)
    catalog = [dict(ra=p.ra.deg, dec=p.dec.deg, phot_g_mean_mag=15 + i / 8) for i, p in enumerate(sky)]
    image = rng.normal(500, 1, (513, 513))
    yy, xx = np.mgrid[:513, :513]
    for i, (x, y) in enumerate(points):
        image += (24 if i < 5 else 3.5) * np.exp(-((xx - x)**2 + (yy - y)**2) / 15)
    header = dict(PIXSCALE=1.0752, TELESCOP="Liverpool Telescope", INSTRUME="RISE", CCDXBIN=2, CCDYBIN=2)
    hints = dict(center_ra=175.54, center_dec=26.73)
    event = Event()
    original = image.copy()
    with patch("app.comparison_stars.query_gaia", return_value=catalog) as query:
        result, metrics = solve(image, header, "", event, hints=hints)
        assert query.call_args.kwargs == {"deep": True}
        assert metrics["matched_stars"] >= 12
        assert metrics["validation_stars"] >= 4 and metrics["validation_rms_pixels"] <= .5
        predicted = np.column_stack(WCS(result).world_to_pixel(sky))
        assert np.linalg.norm(predicted - points, axis=1).max() < 1
    np.testing.assert_array_equal(image, original)
    with pytest.raises(NoGuidedSolution, match="Too few detected"):
        solve(image, {**header, "INSTRUME": "OTHER"}, "", hints=hints, catalog=catalog)
    with pytest.raises(NoGuidedSolution):
        solve(image, header, "", hints=hints, catalog=[dict(row, dec=other["dec"]) for row, other in zip(catalog, reversed(catalog))])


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
