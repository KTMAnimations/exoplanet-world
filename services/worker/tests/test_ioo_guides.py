import hashlib
import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from astropy.wcs import WCS

from app.guided_astrometry import NoGuidedSolution, _ioo_field, ioo_conflict, solve


def camera(dx=0., dy=0.):
    wcs = WCS(naxis=2)
    wcs.wcs.crpix = [1024.5 + dx, 1028.5 + dy]
    wcs.wcs.crval = [346.62, -5.04]
    wcs.wcs.cd = [[0., -.3037 / 3600], [-.3037 / 3600, 0.]]
    wcs.wcs.ctype = ['RA---TAN', 'DEC--TAN']
    return wcs


def header():
    original = camera(.8, -1.2).to_header()
    original.update(TELESCOP="Liverpool Telescope", INSTRUME="IO:O", CCDXBIN=2, CCDYBIN=2,
                    WCS_ERR=0, WCSMATCH=12, WCSNREF=18, PIXSCALE=.3037, **{"DATE-OBS": "2019-08-06T23:35:57"})
    return original


def positions():
    rng = np.random.default_rng(1772)
    return rng.uniform([175, 175], [1870, 1870], (24, 2))


@pytest.fixture(scope="module")
def field():
    pixels = positions()
    sky = camera().pixel_to_world(*pixels.T)
    catalog = [{'ra': star.ra.deg, 'dec': star.dec.deg, 'phot_g_mean_mag': 14. + index / 5}
               for index, star in enumerate(sky)]
    data = np.random.default_rng(395).normal(1000, 10, (2056, 2048)).astype('f4')
    for x, y in pixels:
        rows = slice(round(y) - 24, round(y) + 25)
        cols = slice(round(x) - 24, round(x) + 25)
        yy, xx = np.mgrid[rows, cols]
        data[rows, cols] += 1750 * np.exp(-.5 * (((xx - x) / 3) ** 2 + ((yy - y) / 4) ** 2))
    data.flags.writeable = False
    return data, catalog


def test_ioo_uses_independent_gaia_checks_before_correcting(field):
    data, catalog = field
    with patch("app.comparison_stars.query_gaia", return_value=catalog) as query:
        corrected, metrics = solve(data, header(), "", ioo_challenge=camera(4, -19))
    assert query.call_args.kwargs["deep"] is True
    assert metrics["matched_stars"] >= 12 and metrics["validation_stars"] >= 4
    assert metrics["validation_rms_pixels"] <= .5 and metrics["validation_max_pixels"] <= 1.
    assert metrics["previous_median_error_pixels"] > 15.
    np.testing.assert_allclose(WCS(corrected).all_world2pix([camera().wcs.crval], 0), [[1023.5, 1027.5]], atol=.1)


@pytest.mark.parametrize("change", [{"TELESCOP": "Other"}, {"INSTRUME": "RISE"}, {"CCDXBIN": 1},
                                   {"CCDYBIN": 1}, {"WCS_ERR": 1}, {"WCSMATCH": 9}, {"WCSNREF": 8}])
def test_ioo_leaves_unverified_headers_and_other_cameras_alone(change):
    original = header()
    original.update(change)
    assert not ioo_conflict(original, (2056, 2048), camera(4, -19))


def test_ioo_keeps_consistent_solution_without_catalog_request(field):
    data, _ = field
    assert not ioo_conflict(header(), (2048, 2056), camera(4, -19))
    with patch("app.comparison_stars.query_gaia", side_effect=AssertionError), pytest.raises(NoGuidedSolution):
        solve(data, header(), "", ioo_challenge=camera())


def test_ioo_rejects_sparse_ambiguous_and_inconsistent_star_matches():
    points = positions()
    sky = camera().pixel_to_world(*points.T)
    def verify(pixels, catalog, existing=camera(4, -19)):
        return _ioo_field(pixels, catalog, WCS(header()), existing, camera(), 2048, 2056, lambda _: None)
    assert verify(points, sky) is not None
    assert verify(points, sky, camera()) is None
    assert verify(points[:11], sky) is None
    assert verify(points, sky[:11]) is None
    assert verify(points, sky[np.repeat(np.arange(len(sky)), 2)]) is None
    assert verify(np.vstack([points, points + 1.]), sky) is None
    shifted = points.copy()
    shifted[::3, 1] += 2.
    assert verify(shifted, sky) is None
    shifted = points.copy()
    shifted[1, 1] += 2.
    assert verify(shifted, sky) is None


def test_auto_rechecks_old_astap_without_replacing_manual_wcs(tmp_path, field):
    spec = importlib.util.spec_from_file_location("browser_engine", Path(__file__).parents[2] / "browser_runner" / "engine.py")
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    data, catalog = field
    ref = {"reference_file": "science/reference.fits", "revision": "a" * 64}
    request = {**ref, "planet_name": "TRAPPIST-1 f", "calibrated": False}
    text = camera(4, -19).to_header().tostring()
    old = {**request, "state": "succeeded", "frame_review_revision": ref["revision"], "solver": "astap",
           "geometry_preserved": True, "requested_solver": "auto", "width": 2048, "height": 2056,
           "wcs_header": text, "wcs_sha256": hashlib.sha256(text.encode()).hexdigest()}
    auto = {**request, "automatic_ioo": True}
    chart = dict(ra=346.62, dec=-5.04)
    with patch.object(engine, "_reference_image", return_value=(ref, data, header())), \
            patch.object(engine, "chart", return_value=chart), patch("app.comparison_stars.query_gaia", return_value=catalog) as query:
        manual = engine.adopt_solve(tmp_path, {**request, "solution": old})
        assert manual["solver"] == "astap"
        assert not query.called
        status = engine.solve(tmp_path, {**auto, "status_only": True})
        assert status["ioo_validation_version"] == 1 and status["solver"] == "gaia-pattern"
        assert "superseded_target" not in status
        corrected = engine.solve(tmp_path, auto)
        assert corrected["superseded_wcs_sha256"] == old["wcs_sha256"]
        assert corrected["superseded_target"] == [int(np.floor(v + .5)) for v in manual["markers"][0]["pixel"]]
        np.testing.assert_allclose(corrected["markers"][0]["pixel"], [1023.5, 1027.5], atol=.1)
        assert engine.solve(tmp_path, request) == manual
        assert engine.adopt_solve(tmp_path, {**auto, "solution": old}) == corrected
        assert query.call_count == 1
        assert json.loads(engine._wcs_path(tmp_path, ref, False).read_text()) == old
        override = next(tmp_path.glob("ioo-guides-*.json"))
        override.write_text('{"bad":')
        query.side_effect = OSError("offline")
        assert engine.solve(tmp_path, auto)["solver"] == "astap"
        assert query.call_count == 2
        explicit = {**old, "requested_solver": "astap"}
        assert engine.adopt_solve(tmp_path, {**auto, "solution": explicit})["solver"] == "astap"
        assert query.call_count == 2
