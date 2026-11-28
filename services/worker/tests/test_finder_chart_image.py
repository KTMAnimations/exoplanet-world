"""Drawn finder charts use synthetic survey images, never public downloads."""
import io
import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from PIL import Image

from app import finder_chart_image
from app.image_orientation import image_chart_geometry
from app.finder_chart_image import FinderChartTargetError, FinderChartUnavailable, finder_chart_png

TARGET = (97.6366, 29.6723)
FIELD = finder_chart_image.FIELD_ARCMIN / 60


def survey(size):
    wcs = WCS(naxis=2)
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    wcs.wcs.crval = TARGET
    wcs.wcs.crpix = [(size + 1) / 2, (size + 1) / 2]
    wcs.wcs.cdelt = [-FIELD / size, FIELD / size]
    data = np.random.default_rng(4).normal(1000, 5, (size, size)).astype(np.float32)
    buffer = io.BytesIO()
    fits.PrimaryHDU(data, header=wcs.to_header()).writeto(buffer)
    return buffer.getvalue()


def sequence(state="ready"):
    north = {"ra": "06:30:32.78", "dec": "29:45:20.3", "label": "95", "bands": []}
    east = {"ra": "06:30:55.78", "dec": "29:40:20.3", "label": "109", "bands": []}
    return {"chartid": "X1", "ra": "06:30:32.78", "dec": "29:40:20.3", "comparison_catalog_state": state,
            "photometry": [north, east] if state == "ready" else []}


class Download(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class FinderChartImageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.cache = Path(self.temporary.name)
        self.requested = []

    def tearDown(self):
        self.temporary.cleanup()

    def draw(self, chart, downloads, planet="WASP-12 b", orientation=None, field=None):
        def urlopen(url, timeout=None):
            self.requested.append(url)
            for host, content in downloads.items():
                if host in url:
                    if isinstance(content, Exception):
                        raise content
                    return Download(content)
            raise OSError("unexpected download")
        with patch("app.preview.aavso_reference_chart", return_value=chart) as lookup, \
                patch("urllib.request.urlopen", urlopen):
            image = finder_chart_png(planet, self.cache, orientation, field)
        return image, lookup

    @staticmethod
    def color(image, color, box):
        pixels = np.asarray(Image.open(io.BytesIO(image)).convert("RGB")).astype(int)
        left, top, right, bottom = box
        region = pixels[top:bottom, left:right]
        return int((np.abs(region - np.array(color)).sum(axis=2) < 60).sum())

    def assert_orientation(self, image):
        self.assertEqual(Image.open(io.BytesIO(image)).size, (900, 900))
        blue, red = (31, 95, 191), (214, 39, 40)
        # 5' is 79.7 px. North is drawn down and east to the left (AAVSO "D" orientation).
        self.assertGreater(self.color(image, red, (400, 400, 500, 500)), 50)
        self.assertGreater(self.color(image, blue, (430, 510, 470, 550)), 20)
        self.assertEqual(self.color(image, blue, (430, 350, 470, 390)), 0)
        self.assertGreater(self.color(image, blue, (350, 430, 390, 470)), 20)
        self.assertEqual(self.color(image, blue, (510, 430, 550, 470)), 0)

    def test_draws_the_aavso_sequence_north_down_east_left_and_reuses_the_cache(self):
        image, lookup = self.draw(sequence(), {"skyview.gsfc.nasa.gov": survey(300)})
        self.assertTrue(image.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assert_orientation(image)
        lookup.assert_called_once_with("WASP-12", "WASP-12 b")
        self.assertEqual(len(self.requested), 1)
        self.assertIn("Survey=DSS2+Red", self.requested[0])
        self.assertLess(len(image), 600_000)
        again, lookup = self.draw(sequence(), {})
        self.assertEqual(again, image)
        lookup.assert_not_called()
        self.assertEqual(len(self.requested), 1)

    def test_bins_the_full_resolution_stsci_image_when_skyview_is_down(self):
        image, _ = self.draw(sequence(), {"skyview.gsfc.nasa.gov": OSError("timed out"), "archive.stsci.edu": survey(1800)})
        self.assertEqual([url.split("?")[0] for url in self.requested],
                         ["https://skyview.gsfc.nasa.gov/cgi-bin/images", "https://archive.stsci.edu/cgi-bin/dss_search"])
        from urllib.parse import parse_qs, urlsplit
        fallback = parse_qs(urlsplit(self.requested[1]).query)
        self.assertLessEqual(float(fallback["w"][0]), 60)
        self.assertLessEqual(float(fallback["h"][0]), 60)
        self.assert_orientation(image)

    def test_rotated_and_reflected_detector_axes_match_survey_pixels_and_markers(self):
        catalog = sequence()
        target = finder_chart_image._position(catalog["ra"], catalog["dec"])
        stamp = survey(300)
        with fits.open(io.BytesIO(stamp)) as hdus:
            survey_wcs = WCS(hdus[0].header)
        source = np.zeros((300, 300), dtype=np.float32)
        source[105, 117] = 1
        star = survey_wcs.pixel_to_world(117, 105)
        angle = np.deg2rad(37)
        rotation = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
        images = []
        for parity in (-1, 1):
            camera = WCS(naxis=2)
            camera.wcs.ctype = ["RA---TAN", "DEC--TAN"]
            camera.wcs.crpix = [450.5, 450.5]
            camera.wcs.crval = [target.ra.deg, target.dec.deg]
            camera.wcs.cd = rotation @ np.diag([parity, 1.]) * FIELD / 900
            orientation = image_chart_geometry(camera.to_header(), 900, 900)["chart_orientation"]
            chart, _ = self.draw(catalog, {"skyview.gsfc.nasa.gov": stamp}, orientation=orientation)
            images.append(chart)
            for entry in catalog["photometry"]:
                x, y = camera.world_to_pixel(finder_chart_image._position(entry["ra"], entry["dec"]))
                x, y = round(float(x)), 899 - round(float(y))
                self.assertGreater(self.color(chart, (31, 95, 191), (x - 14, y - 14, x + 15, y + 15)), 45)
            pixels, _ = finder_chart_image._orient_field(source, survey_wcs, target, finder_chart_image._chart_matrix(orientation))
            y, x = np.unravel_index(np.nanargmax(pixels), pixels.shape)
            np.testing.assert_allclose([x, y], camera.world_to_pixel(star), atol=1)
        self.assertNotEqual(*images)
        self.assertEqual(len(self.requested), 1, "Camera orientation changes reuse the public survey field")

    def test_lt_fields_preserve_off_axis_positions_and_detector_edges(self):
        # Public RISE q_e_20130830_1_1_1_1 and IO:O h_e_20190125_44_1_1_1.
        for width, height, center, crpix, cd in (
            (513, 513, (278.546951837, 35.694450005), (261, 262),
             [[3.9380138e-5, -2.91800467e-4], [-2.91800467e-4, -3.9380138e-5]]),
            (2048, 2056, (97.634508172, 29.689138347), (1024, 1024),
             [[-8.4228682e-5, 2.31346e-7], [2.31346e-7, 8.4228682e-5]])):
            detector = WCS(naxis=2)
            detector.wcs.ctype = ["RA---TAN", "DEC--TAN"]
            detector.wcs.crval, detector.wcs.crpix, detector.wcs.cd = center, crpix, cd
            geom = image_chart_geometry(detector, width, height)
            matrix = finder_chart_image._chart_matrix(geom["chart_orientation"])
            ra, dec, w, h = finder_chart_image._chart_field(geom["chart_field"], geom["chart_orientation"])
            with patch("app.finder_chart_image.PIXELS", 256):
                pixels, chart = finder_chart_image._orient_field(np.zeros((height, width), dtype=np.float32),
                    detector, finder_chart_image._position(ra, dec), matrix, (w, h))
            rows, cols = pixels.shape
            x = np.array([.02, .78, .98])
            y = np.array([.05, .1, .96])
            target_and_stars = detector.pixel_to_world(x * width - .5, y * height - .5)
            chart_x, chart_y = chart.world_to_pixel(target_and_stars)
            np.testing.assert_allclose(chart_x, x * cols - .5, atol=.15)
            np.testing.assert_allclose(chart_y, y * rows - .5, atol=.15)
            header = detector.to_header()
            header.update(TELESCOP="Liverpool Telescope", WCS_ERR=1)
            self.assertTrue(image_chart_geometry(header, width, height)["chart_nominal"])
            self.assertFalse(geom["chart_nominal"])

    def test_reference_solution_distortion_survives_resizing_to_chart_pixels(self):
        from astropy.wcs import Sip
        detector = WCS(naxis=2)
        detector.wcs.ctype = ["RA---TAN-SIP", "DEC--TAN-SIP"]
        detector.wcs.crval, detector.wcs.crpix = TARGET, [240., 257.]
        detector.wcs.cd = [[.00006, .00029], [.00029, -.00006]]
        detector.wcs.radesys, detector.wcs.equinox = "FK5", 2000.
        a, b = np.zeros((3, 3)), np.zeros((3, 3))
        a[2, 0], b[1, 1] = 2.3e-5, 4.7e-5
        detector.sip = Sip(a, b, None, None, detector.wcs.crpix)
        field = image_chart_geometry(detector, 513, 500)["chart_field"]
        chart = finder_chart_image._chart_projection(field.split("|")[1])
        x, y = np.array([5., 221., 509.]), np.array([490., 200., 5.])
        xx, yy = chart.world_to_pixel(detector.pixel_to_world(x, y))
        np.testing.assert_allclose((xx+.5)*513/chart.pixel_shape[0]-.5, x, atol=.001)
        np.testing.assert_allclose((yy+.5)*500/chart.pixel_shape[1]-.5, y, atol=.001)
        for encoded in ("{}", '[]', '{"NAXIS1":1000000}', 'a' * 4000):
            with self.assertRaises(FinderChartTargetError):
                finder_chart_image._chart_projection(encoded)

    def test_field_specific_charts_keep_the_reference_pointing_in_the_cache_key(self):
        orientation = "-1,0,0,1"
        for field in ["0,0,nan,9", "99,91,9,9", "97,29,99,9", "a"]:
            with self.assertRaises(FinderChartTargetError):
                self.draw(sequence(), {}, orientation=orientation, field=field)
        for ra in ["97.636", "97.637"]:
            field = f"{ra},29.68,10.3,10.4"
            image, _ = self.draw(sequence(), {"skyview.gsfc.nasa.gov":survey(300)}, orientation=orientation, field=field)
            self.assertEqual(Image.open(io.BytesIO(image)).size, (891, 900))
        self.assertEqual(len(list(self.cache.glob("*.png"))), 2)
        self.assertEqual(len(self.requested), 1, "Small pointing offsets reuse the same DSS tile")

    def test_missing_wcs_and_invalid_orientation(self):
        self.assertIsNone(image_chart_geometry(fits.Header(), 900, 900)["chart_orientation"])
        for invalid in ("1,0,0,nan", "1,0,1,0", "", "9,0,0,1"):
            with self.assertRaises(FinderChartTargetError):
                self.draw(sequence(), {}, orientation=invalid)
        self.assertEqual(self.requested, [])

    def test_a_chart_without_aavso_labels_is_drawn_again_next_time(self):
        self.draw(sequence("unavailable"), {"skyview.gsfc.nasa.gov": survey(300)})
        self.draw(sequence("unavailable"), {"skyview.gsfc.nasa.gov": survey(300)})
        self.assertEqual(len(self.requested), 2)
        self.assertEqual(list(self.cache.glob("*.png")), [])

    def test_crowded_labels_avoid_each_other_the_crosshair_and_other_stars(self):
        radius, width, height = 10.4, 900, 900
        # A tight group like HAT-P-23's sequence around the target crosshair.
        markers = [(450 + dx, 450 + dy, label) for dx, dy, label in (
            (-40, 50, "127"), (-32, 52, "121"), (10, 55, "125"), (-60, 20, "126"), (-80, 10, "125"), (25, 25, "128"),
            (60, 2, "132"), (-35, -30, "131"), (-33, -50, "121"), (20, -40, "130"), (35, -45, "128"), (445, 0, "142"))]
        crosshair = [(458, 447, 488, 453), (412, 447, 442, 453), (447, 458, 453, 488), (447, 412, 453, 442)]
        measure = lambda text: (6.5 * len(text), 11)  # noqa: E731
        placed = finder_chart_image._label_positions(markers, crosshair, radius, width, height, measure)
        self.assertEqual(sorted(label for *_, label in placed), sorted(label for *_, label in markers))
        boxes = [(left, bottom, left + measure(label)[0], bottom + measure(label)[1]) for left, bottom, label in placed]

        def overlaps(first, second):
            return min(first[2], second[2]) > max(first[0], second[0]) and min(first[3], second[3]) > max(first[1], second[1])

        def gap(box, x, y):
            return math.dist((x, y), (min(max(x, box[0]), box[2]), min(max(y, box[1]), box[3])))
        for index, (box, (*_, label)) in enumerate(zip(boxes, placed)):
            self.assertFalse(any(overlaps(box, other) for other in boxes[index + 1:]))
            self.assertFalse(any(overlaps(box, other) for other in crosshair))
            self.assertTrue(all(gap(box, x, y) >= radius for x, y, _ in markers), label)
            self.assertTrue(0 <= box[0] and box[2] <= width and 0 <= box[1] and box[3] <= height)
            self.assertLessEqual(min(gap(box, x, y) for x, y, name in markers if name == label), radius + 12)
        # Labels sit beside their own star: right of it when nothing is in the way.
        lone = finder_chart_image._label_positions([(200, 200, "95")], [], radius, width, height, measure)
        self.assertEqual(lone, [(200 + radius + 2, 200 - 5.5, "95")])

    def test_invalid_names_and_outages_are_reported_without_a_chart(self):
        for planet in ["WASP-12", "", "WASP/12 b", f"{'x' * 79} b"]:
            with self.assertRaises(FinderChartTargetError):
                self.draw(sequence(), {}, planet)
        self.assertEqual(self.requested, [])
        with self.assertRaises(FinderChartUnavailable):
            self.draw({}, {"skyview.gsfc.nasa.gov": survey(300)})
        with self.assertRaises(FinderChartUnavailable):
            self.draw(sequence(), {"skyview.gsfc.nasa.gov": OSError("down"), "archive.stsci.edu": b"<html>Busy</html>"})
        self.assertEqual(list(self.cache.glob("*.png")), [])


class BrowserFinderChartTests(unittest.TestCase):
    def test_browser_reviews_show_the_drawn_chart_without_sending_observation_data(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("browser_chart_engine", Path(__file__).resolve().parents[2] / "browser_runner" / "engine.py")
        engine = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(engine)
        with patch("app.preview.reference_chart", return_value=sequence()) as lookup:
            chart = engine.chart(Path("/observation"), " WASP-12 b ", display=True)
        self.assertEqual(chart, {"host": "WASP-12", "chart_id": "X1", "image_url": "/api/finder-chart?planet_name=WASP-12+b"})
        self.assertEqual(lookup.call_args.args, (Path("/observation/dataset"), "WASP-12", " WASP-12 b "))
        with patch("app.preview.reference_chart", return_value={**sequence("unavailable"), "chartid": None}):
            chart = engine.chart(Path("/observation"), "WASP-12 b", display=True)
        self.assertNotIn("image_url", chart)
        self.assertIn("skyview.gsfc.nasa.gov", chart["atlas_url"])


class FinderChartEndpointTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {"EXORELAY_WORK_ROOT": self.temporary.name, "EXORELAY_WORKER_TOKEN": "fixture-token"})
        self.environment.start()
        from fastapi.testclient import TestClient
        from app import main
        self.client = TestClient(main.app)

    def tearDown(self):
        self.environment.stop()
        self.temporary.cleanup()

    def test_endpoint_requires_the_worker_token_and_maps_failures(self):
        headers = {"Authorization": "Bearer fixture-token"}
        with patch("app.finder_chart_image.finder_chart_png", return_value=b"\x89PNG fixture") as draw:
            self.assertEqual(self.client.get("/finder-chart", params={"planet_name": "WASP-12 b"}).status_code, 401)
            draw.assert_not_called()
            response = self.client.get("/finder-chart", params={"planet_name": "WASP-12 b"}, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.content, b"\x89PNG fixture")
        self.assertEqual(draw.call_args.args[0], "WASP-12 b")
        self.assertEqual(draw.call_args.args[1].name, "finder-charts")
        for error, status in ((FinderChartTargetError("Enter the complete planet name."), 422),
                              (FinderChartUnavailable("Sky survey image unavailable. Try again."), 502)):
            with patch("app.finder_chart_image.finder_chart_png", side_effect=error):
                response = self.client.get("/finder-chart", params={"planet_name": "WASP-12 b"}, headers=headers)
            self.assertEqual(response.status_code, status)
            self.assertEqual(response.json()["detail"], str(error))


class UndrawableFieldTests(unittest.TestCase):
    def test_a_header_field_wider_than_the_chart_service_draws_keeps_only_its_orientation(self):
        # A Liverpool RISE frame of GJ 436 (2010-06-19) carried a pipeline WCS of 19.6 arcsec/pixel.
        wide = WCS(naxis=2)
        wide.wcs.ctype = ["RA---TAN", "DEC--TAN"]
        wide.wcs.crval, wide.wcs.crpix = (158.76, -18.48), [257., 257.]
        wide.wcs.cd = [[.00209, -.00505], [.0051, .00209]]
        geometry = image_chart_geometry(wide, 513, 513)
        self.assertIsNone(geometry["chart_field"])
        self.assertTrue(geometry["chart_orientation"])
        wide.wcs.cd = np.array(wide.wcs.cd) / 18
        self.assertTrue(image_chart_geometry(wide, 513, 513)["chart_field"].startswith("158.76"))


if __name__ == "__main__":
    unittest.main()
