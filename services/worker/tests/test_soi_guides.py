"""Automatic detector choice for SOAR reference guides."""
import hashlib
import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from astropy.io import fits
from astropy.wcs import WCS

from app.guided_astrometry import NoGuidedSolution, solve


@pytest.fixture()
def engine():
    path = Path(__file__).parents[2] / "browser_runner" / "engine.py"
    spec = importlib.util.spec_from_file_location("browser_engine", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def field():
    camera = WCS(naxis=2)
    camera.wcs.crpix = [1033., 963.]
    camera.wcs.crval = [359.39, -41.24]
    camera.wcs.cdelt = [-.154 / 3600, .154 / 3600]
    camera.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    camera.wcs.name = "SOI-RIGHT"
    left = np.array([[305, 1810], [71, 112], [863, 1400], [370, 915], [156, 1550],
                     [686, 572], [570, 1585], [950, 340], [255, 1121]])
    right = np.array([[1091, 340], [1990, 1527], [1665, 789], [1487, 1856],
                      [1873, 270], [1246, 785], [1999, 1945], [1171, 1314]])
    sky = camera.pixel_to_world(*np.vstack((left - [53, 3], right)).T)
    catalog = [dict(ra=star.ra.deg, dec=star.dec.deg, phot_g_mean_mag=11 + i / 4) for i, star in enumerate(sky)]
    image = np.random.default_rng(502).normal(100, 1, (2028, 2048))
    yy, xx = np.mgrid[-12:13, -12:13]
    for i, (x, y) in enumerate(np.vstack((left, right))):
        image[y-12:y+13, x-12:x+13] += (2000 - 55*i) * np.exp(-(xx**2 + yy**2) / 8.)
    header = fits.Header({"NLLAYOUT": "soi-563", "PIXSCALE": .154, "RA": 359.39, "DEC": -41.24,
                          "DATE-OBS": "2008-10-22T01:38:32.200", "INSTRUME": "SOI"})
    ref = {"reference_file": "science/noirlab-" + "a" * 32 + ".fits.fz", "revision": "b" * 64}
    request = {**ref, "planet_name": "WASP-5 b", "calibrated": False}
    text = camera.to_header().tostring()
    saved = {**request, "frame_review_revision": ref["revision"], "solver": "gaia-pattern",
             "state": "succeeded", "width": 2048, "height": 2028, "geometry_preserved": True,
             "wcs_header": text, "wcs_sha256": hashlib.sha256(text.encode()).hexdigest()}
    return ref, image, header, request, saved, catalog


@pytest.mark.parametrize(("instrument", "layout"), [("SOI", "soi-563"), ("soi", "soi-568")])
def test_auto_verifies_other_chip_and_keeps_manual_solution(tmp_path, field, engine, instrument, layout):
    ref, data, header, request, saved, catalog = field
    header["INSTRUME"], header["NLLAYOUT"] = instrument, layout
    auto = {**request, "automatic_soi": True}
    with patch.object(engine, "_reference_image", return_value=(ref, data, header)), \
            patch.object(engine, "chart", return_value=catalog[0]) as chart, \
            patch("app.comparison_stars.query_gaia", return_value=catalog) as query:
        manual = engine.adopt_solve(tmp_path, {**request, "solution": saved})
        assert manual["markers"] == []
        assert engine.solve(tmp_path, {**auto, "status_only": True})["reference_status_only"]
        assert engine.solve(tmp_path, {**auto, "force": True}) == manual
        assert engine.solve(tmp_path, {**auto, "solver": "astap"}) == manual
        query.assert_not_called()
        corrected = engine.solve(tmp_path, auto)
        assert corrected["automatic_soi"] and corrected["soi_validation_version"] == 1
        assert corrected["superseded_wcs_sha256"] == saved["wcs_sha256"]
        assert corrected["wcs_sha256"] != saved["wcs_sha256"]
        assert corrected["matched_stars"] == 17 and corrected["validation_stars"] == 5
        assert corrected["validation_rms_pixels"] < .1
        assert corrected["markers"][0]["kind"] == "catalog-target"
        np.testing.assert_allclose(corrected["markers"][0]["pixel"], [305., 1810.], atol=.1)
        assert engine.solve(tmp_path, auto) == corrected
        assert engine.solve(tmp_path, request) == manual
        assert json.loads(engine._wcs_path(tmp_path, ref, False).read_text()) == saved
        chart.return_value = catalog[-1]
        assert engine.solve(tmp_path, auto)["wcs_sha256"] == saved["wcs_sha256"]
        query.assert_called_once()
        chart.return_value = catalog[0]
        sidecar = next(tmp_path.glob("soi-guides-*.json"))
        sidecar.write_text('{"broken":')
        query.side_effect = OSError("offline")
        assert engine.solve(tmp_path, auto)["markers"] == []
        assert query.call_count == 2
        for changed in ({"planet_name": "WASP-22 b"}, {"requested_solver": "astap"}, {"solver": "astap"},
                        {"wcs_sha256": "0" * 64}, {"frame_review_revision": "f" * 64}):
            engine._wcs_path(tmp_path, ref, False).write_text(json.dumps({**saved, **changed}))
            assert engine.solve(tmp_path, auto)["markers"] == []
        assert query.call_count == 2


def test_auto_uses_verified_gaia_position_only_for_matching_soi_target(tmp_path, field, engine):
    ref, image, header, request, _, catalog = field
    header = header.copy()
    header["NLLAYOUT"] = "soi-567"
    target = catalog[11]
    chart = {**target, "dec": target["dec"] + .154 * 6 / 3600, "photometry": [{**catalog[12], "label": "123"}]}
    auto = {**request, "automatic_soi": True}
    with patch.object(engine, "_reference_image", return_value=(ref, image, header)), \
            patch.object(engine, "chart", return_value=chart), \
            patch("app.comparison_stars.query_gaia", return_value=catalog), \
            patch("app.archive_host_positions.position", return_value=(target["ra"], target["dec"])):
        result = engine.solve_local(tmp_path, auto)
        assert result["state"] == "succeeded"
        assert 2008 < result["target_position"]["position_epoch"] < 2009
        assert [marker["kind"] for marker in result["markers"]] == ["catalog-target", "catalog-comparison"]
        np.testing.assert_allclose(result["markers"][0]["pixel"], [1665, 789], atol=.1)
        np.testing.assert_allclose(result["markers"][1]["pixel"], [1487, 1856], atol=.1)
        for options in (request, {**auto, "planet_name": "WASP-22 b"}, {**auto, "solver": "astap"}):
            np.testing.assert_allclose(engine.solve(tmp_path, options)["markers"][0]["pixel"], [1665, 795], atol=.1)


def test_corrected_comparisons_require_current_target_and_digest(tmp_path, field, engine):
    ref, data, header, request, saved, catalog = field
    with patch.object(engine, "_reference_image", return_value=(ref, data, header)), \
            patch.object(engine, "chart", return_value=catalog[0]), \
            patch("app.comparison_stars.query_gaia", return_value=catalog) as query:
        corrected = engine.adopt_solve(tmp_path, {**request, "automatic_soi": True, "solution": saved})
    query.assert_called_once()
    suggestion = {**request, "target": [305, 1810], "filter_name": "I", "wcs_digest": corrected["wcs_sha256"]}
    with patch("app.reference_context.reference_context", return_value=ref), \
            patch("app.calibration.read_image", return_value=(data, header)), \
            patch("app.frame_exclusions.load_exclusions", return_value=[]), \
            patch("app.comparison_stars.recommend", return_value={"stars": [], "warnings": []}) as recommend:
        engine.suggestions(tmp_path, suggestion)
        assert recommend.call_args.args[3].wcs.name == "SOI-LEFT"
        for change in ({"target": [360, 1810]}, {"wcs_digest": "0" * 64}, {"planet_name": "WASP-22 b"}):
            with pytest.raises(ValueError, match="plate solution changed"):
                engine.suggestions(tmp_path, {**suggestion, **change})
        recommend.assert_called_once()


def test_other_detector_requires_catalog_geometry_and_measured_target(tmp_path, field, engine):
    ref, data, header, request, saved, catalog = field
    target = [catalog[0]["ra"], catalog[0]["dec"]]
    for rows in (catalog[1:], [catalog[0], *catalog]):
        with pytest.raises(NoGuidedSolution, match="unique Gaia counterpart"):
            solve(data, header, "", catalog=rows, soi_target=target)
    with pytest.raises(NoGuidedSolution, match="two SOI detectors"):
        solve(data, {**header, "NLLAYOUT": "other"}, "", catalog=catalog, soi_target=target)
    with pytest.raises(NoGuidedSolution):
        solve(data, header, "", catalog=catalog[:-2], soi_target=target)
    missing = data.copy()
    missing[1790:1831, 285:326] = 100.
    wrong = fits.Header.fromstring(saved["wcs_header"])
    wrong["CRPIX1"] += 100
    text = wrong.tostring()
    shifted = {**saved, "wcs_header": text, "wcs_sha256": hashlib.sha256(text.encode()).hexdigest()}
    for pixels, source in ((missing, saved), (data, shifted)):
        with patch.object(engine, "_reference_image", return_value=(ref, pixels, header)), \
                patch.object(engine, "chart", return_value=catalog[0]), \
                patch("app.comparison_stars.query_gaia", return_value=catalog) as query:
            result = engine.adopt_solve(tmp_path, {**request, "automatic_soi": True, "solution": source})
            query.assert_called_once()
            assert result["markers"] == [] and result["wcs_sha256"] == source["wcs_sha256"]
            assert not list(tmp_path.glob("soi-guides-*.json"))
