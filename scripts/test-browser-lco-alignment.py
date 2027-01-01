"""check independent field and target motion"""
from pathlib import Path
import json
import sys
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from astropy.io import fits

services = Path(__file__).resolve().parents[1] / "services"
sys.path[:0] = [str(services / name) for name in ("browser_runner", "worker")]
from engine import aligned_lco_frames, staged_lco_motion, use_lco_motion


class LcoAlignment(unittest.TestCase):
    def test_independent_target(self):
        anchors = [(144, 144), (430, 110), (727, 110), (157, 430), (735, 448), (148, 736), (430, 736), (730, 730)]
        target = (430, 430)
        y, x = np.mgrid[-10:11, -10:11]
        star = 400 * np.exp(-(x*x + y*y) / 8)
        with TemporaryDirectory() as directory:
            dataset = Path(directory)

            def image(name, shift=(7, -3), error=4, field=anchors, offset=0, saturated=False, band="r"):
                pixels = np.random.default_rng(1).normal(1000, 2, (900, 900)).astype("f4")
                mask = np.zeros_like(pixels, dtype="u1")
                for cx, cy in field + ([] if offset is None else [(target[0] + offset, target[1])]):
                    u, v = cx + shift[0], cy + shift[1]
                    pixels[v-10:v+11, u-10:u+11] += star
                if saturated:
                    mask[v, u] = 2
                sci = fits.ImageHDU(pixels, name="SCI")
                sci.header.update(ORIGIN="LCOGT", RLEVEL=91, WCSERR=error, EXPTIME=60, FILTER=band,
                                  TELESCOP="1m0", INSTRUME="camera", L1IDBIAS="b", L1IDFLAT="f")
                fits.HDUList([fits.PrimaryHDU(), sci, fits.ImageHDU(mask, name="BPM")]).writeto(dataset / name)
                return name

            reference = image("start", shift=(0, 0), error=0)
            files = [image("moved"), image("wrong", offset=5), image("missing", offset=None),
                     image("masked", saturated=True), image("sparse", field=anchors[:3]),
                     image("other-band", band="i"), image("other-error", error=1), "unavailable"]
            shifts = {}
            self.assertEqual(aligned_lco_frames(dataset, files, reference, target, shifts), ["moved"])
            np.testing.assert_allclose(shifts["moved"], (7, -3), atol=.1)
            self.assertEqual(aligned_lco_frames(dataset, files, "moved", target), [])
            self.assertEqual(aligned_lco_frames(dataset, files, reference, (434, 435)), [])
            (dataset / "science-input").mkdir()
            (dataset / "dataset").mkdir()
            (dataset / "observation-review.json").write_text(json.dumps({"frames": [{"path": reference}, {"path": "moved"}]}))
            for name in (reference, "moved"):
                (dataset / name).rename(dataset / "dataset" / name)
            manifest = dataset / "science-input/lco-inputs.json"
            manifest.write_text(json.dumps({"files": {"000000.fits": {"source": "dataset/start"},
                                                     "000001.fits": {"source": "dataset/moved"}}}))
            selection = SimpleNamespace(reference_frame=reference, target=target, excluded_frames=[])
            verified = staged_lco_motion(dataset, selection)
            self.assertEqual(verified, {"000001.fits": shifts["moved"]})
            selection.reference_frame = "moved"
            with self.assertRaises(ValueError):
                staged_lco_motion(dataset, selection)

    def test_catalog_registration(self):
        from app.reference_context import review_revision
        from app.observation_settings import SETTINGS_VERSION
        from app.lco_registration import catalog_motion, _field_shift
        from astropy.wcs import WCS
        from unittest.mock import patch
        import engine
        import hashlib

        stars = np.array([(75, 59), (337, 78), (580, 74), (115, 361), (552, 365),
                          (72, 584), (307, 550), (546, 575)])
        target = (325, 329)
        self.assertIsNone(_field_shift(stars, np.vstack((stars + 15, stars - 15))))
        with TemporaryDirectory() as folder, patch.object(engine, "ROOT", Path(folder)), patch.object(engine, "_lco_motion", None):
            root = engine.root_for("a" * 36)
            data = root / "dataset"
            data.mkdir()

            def image(name, dx, *, dy=-5, offset=0, masked=False, band="r", gain=1., exposure=60.,
                      count=8, duplicate=False, empty=False, without=False, flagged=False, broad=False):
                points = np.vstack((stars[:count], target)) + [dx, dy]
                points[-1, 0] += offset
                if duplicate:
                    points = np.vstack((points, points[-1] + [2, 2]))
                x, y = points[-1]
                values = np.random.default_rng(1).normal(400, 2, (650, 650)).astype("f4")
                mask = np.zeros_like(values, dtype="u1")
                yy, xx = np.mgrid[-12:13, -12:13]
                if broad:
                    values[y-12:y+13, x-12:x+13] += 3000 * np.exp(-(xx**2 + yy**2) / 58)
                elif not empty:
                    values[y-12:y+13, x-12:x+13] += 500 * np.exp(-(xx**2 + yy**2) / 7)
                else:
                    values[y-6:y+7, x-6:x+7] = 400
                if masked:
                    mask[y, x] = 2
                science = fits.ImageHDU(values, name="SCI")
                science.header.update(ORIGIN="LCOGT", RLEVEL=91, WCSERR=4, EXPTIME=exposure, REQTIME=60,
                                      GAIN=gain, FILTER=band, TELESCOP="1m0", INSTRUME="camera",
                                      L1IDBIAS="b", L1IDFLAT="f", SATURATE=50000, MAXLIN=45000)
                flags = np.zeros(len(points))
                if flagged:
                    flags[count:] = 17
                columns = dict(xwin=points[:, 0]+1, ywin=points[:, 1]+1, flux=120, fluxerr=2, flag=flags, a=2., b=1.7)
                catalog = fits.BinTableHDU.from_columns([
                    fits.Column(name=key, format="D", array=np.broadcast_to(value, len(points)))
                    for key, value in columns.items()], name="CAT")
                hdus = [fits.PrimaryHDU(), science, fits.ImageHDU(mask, name="BPM")]
                fits.HDUList(hdus if without else hdus + [catalog]).writeto(data / name)
                return name

            first = image("first.fits", 0, dy=0)
            good = [first, *[image(f"moved{i}.fits", i, exposure=60.04) for i in range(1, 6)]]
            rejected = [image("wrong.fits", 7, offset=5), image("masked.fits", 3, masked=True),
                        image("few.fits", 4, count=5), image("other.fits", 5, band="i"),
                        image("gain.fits", 5, gain=3), image("long.fits", 3, exposure=90.),
                        image("two.fits", 3, duplicate=True), image("no-star.fits", 4, empty=True),
                        image("no-cat.fits", 3, without=True)]
            files = good + rejected
            expected = {path: (i, -5 if i else 0) for i, path in enumerate(good)}
            self.assertEqual(catalog_motion(data, files, first, target), expected)
            self.assertEqual(catalog_motion(data, files, first, (505, 495)), {})
            self.assertEqual(catalog_motion(data, files * 25, first, target), {})
            flagged = image("flagged.fits", 0, dy=0, flagged=True)
            ambiguous = image("ambiguous.fits", 0, dy=0, flagged=True, duplicate=True)
            replacement = catalog_motion(data, [flagged, *rejected, *good[1:]], flagged, target)
            self.assertEqual(replacement, {})
            self.assertEqual(replacement.alternate, good[1])
            broad = image("broad.fits", 0, dy=0, broad=True)
            alternate = catalog_motion(data, [broad, *good[1:]], broad, target)
            self.assertEqual(alternate, {})
            self.assertEqual(alternate.alternate, good[1])
            self.assertNotIn(broad, catalog_motion(data, [first, broad, *good[1:]], first, target))
            for bad in [image("masked-wide.fits", 0, dy=0, broad=True, masked=True),
                        image("duplicate-wide.fits", 0, dy=0, broad=True, duplicate=True),
                        image("blank.fits", 0, dy=0, empty=True)]:
                rejected_anchor = catalog_motion(data, [bad, *good], bad, target)
                self.assertIsNone(getattr(rejected_anchor, "alternate", None))
            for group in [[flagged, *rejected], [ambiguous, first], [flagged, *rejected * 3, first], [first, flagged, good[1]]]:
                ref = ambiguous if group[0] == ambiguous else flagged
                invalid = catalog_motion(data, group, ref, target)
                self.assertEqual(invalid, {})
                self.assertIsNone(getattr(invalid, "alternate", None))
            review = {"settings_version": SETTINGS_VERSION, "target_metadata": {}, "frames": [
                {"path": name, "width": 650, "height": 650, "error": None} for name in files]}
            (root / "observation-review.json").write_text(json.dumps(review))
            with patch("app.inspector.calibration_review", return_value={"counts": {}}):
                refreshed = engine.dispatch(dict(jobId=root.name, command="review", check_gains="1"))
            self.assertEqual(refreshed["gain_groups"][0][first], 0)
            self.assertEqual(refreshed["gain_groups"][0]["gain.fits"], 1)
            self.assertNotIn("gain_groups", engine.read_json(root / "observation-review.json"))
            revision = review_revision(review)
            name = "K2-31 b"
            request = dict(jobId=root.name, command="target-check", reference_file=first, target=target, revision=revision,
                           calibrated=False, registration_planet=name, check_alignment=files)
            wcs = WCS(naxis=2)
            wcs.wcs.crpix = np.array(target) + 1
            wcs.wcs.crval = [21, -17]
            wcs.wcs.cdelt = [-.0001, .0001]
            wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
            text = wcs.to_header().tostring()
            solution = dict(width=650, height=650, state="succeeded", solver="astap", planet_name=name,
                            reference_file=first, frame_review_revision=revision, wcs_header=text,
                            wcs_sha256=hashlib.sha256(text.encode()).hexdigest())
            path = engine._wcs_path(root, request, False)
            for changes in [dict(solver="header"), dict(superseded=True), dict(planet_name="Wrong b"),
                            dict(frame_review_revision="old"), dict(calibrated=True), dict(reference_file="other")]:
                path.write_text(json.dumps({**solution, **changes}))
                self.assertEqual(engine.checked_catalog_motion(root, files, first, revision, target, name)[0], {})
            path.write_text(json.dumps(solution))
            with patch("app.lco_registration.catalog_motion", return_value=replacement):
                choice = engine.dispatch(request)
                self.assertEqual(choice["aligned"], [])
                self.assertEqual(choice["alternate_reference"], good[1])
            result = engine.dispatch(request)
            self.assertEqual(result["state"], "clear")
            self.assertEqual(set(result["aligned"]), set(good))
            selection = SimpleNamespace(reference_frame=first, target=target, planet_name=name, excluded_frames=rejected)
            inputs = root / "science-input"
            inputs.mkdir()
            staged = {f"{i:06d}.fits": {"source": "dataset/" + source} for i, source in enumerate(good)}
            manifest = inputs / "lco-inputs.json"
            manifest.write_text(json.dumps({"files": staged}))
            verified = staged_lco_motion(root, selection, catalog=True)
            self.assertEqual(verified["000005.fits"], (5, -5))
            with patch.object(engine, "_lco_motion", None):
                self.assertEqual(staged_lco_motion(root, selection, catalog=True), verified)
                with patch("app.lco_registration.catalog_motion", return_value={first: (0, 0)}):
                    with self.assertRaises(ValueError):
                        staged_lco_motion(root, selection, catalog=True)
            path.write_text(json.dumps({**solution, "wcs_sha256": "invalid"}))
            with self.assertRaises(ValueError):
                staged_lco_motion(root, selection, catalog=True)
            path.write_text(json.dumps(solution))
            staged.pop("000005.fits")
            manifest.write_text(json.dumps({"files": staged}))
            with self.assertRaises(ValueError):
                staged_lco_motion(root, selection, catalog=True)

    def test_defocused_target(self):
        from app.lco_registration import catalog_motion
        stars = np.array([(72, 81), (337, 78), (580, 74), (115, 361), (552, 365),
                          (72, 584), (307, 550), (546, 575)])
        target = np.array([325, 329])
        yy, xx = np.mgrid[-25:26, -25:26]

        with TemporaryDirectory() as directory:
            data = Path(directory)

            def make(name, shift=(3, 5), offset=0, radius=6, anchors=8):
                x, y = target + shift + np.array([offset, 0])
                mask = np.zeros((650, 650), dtype="u1")
                values = np.random.default_rng(3).normal(400, 2, (650, 650)).astype("f4")
                profile = 450 * np.exp(-((np.hypot(xx, yy) - radius) ** 2) / 5)
                if name == "masked":
                    mask[y + 6, x] = 2
                if name == "incomplete":
                    profile[yy > 1] = 0
                if name == "blend":
                    profile = sum(500 * np.exp(-((xx - i) ** 2 + yy**2) / 6) for i in (-5, 5))
                if name == "flat":
                    profile *= 0
                if name == "faint":
                    profile *= .02
                if name == "point":
                    profile = 400 * np.exp(-(xx**2 + yy**2) / 8)
                values[y-25:y+26, x-25:x+26] += profile
                science = fits.ImageHDU(values, name="SCI")
                science.header.update(ORIGIN="LCOGT", RLEVEL=91, WCSERR=0, EXPTIME=60,
                                      SATURATE=700 if name == "saturated" else 50000, MAXLIN=45000,
                                      GAIN=1., FILTER="r", TELESCOP="0m4", INSTRUME="camera", L1IDBIAS="b", L1IDFLAT="f")
                if name == "no-limit":
                    del science.header["MAXLIN"]
                points = np.vstack((stars[:anchors] + shift, [x-1, y], [x+1, y]))
                flags = np.array([0] * anchors + [1, 1])
                if name == "neighbor":
                    points[-1, 0] += 10
                if name == "separate":
                    flags[-2:] = 0
                columns = dict(xwin=points[:, 0]+1, ywin=points[:, 1]+1, flux=120, fluxerr=2, flag=flags, a=2., b=1.7)
                catalog = fits.BinTableHDU.from_columns([
                    fits.Column(name=key, format="D", array=np.broadcast_to(value, len(points)))
                    for key, value in columns.items()], name="CAT")
                fits.HDUList([fits.PrimaryHDU(), science, fits.ImageHDU(mask, name="BPM"), catalog]).writeto(data / name)
                return name

            reference = make("reference", (0, 0))
            other = make("other", (-7, 5))
            reject = [make(name) for name in ("masked", "saturated", "no-limit", "blend", "neighbor", "separate",
                                               "incomplete", "flat", "point", "faint")]
            files = [reference, other, *reject, make("moved", offset=4), make("sparse", anchors=5), make("different", radius=9)]
            shifts = catalog_motion(data, files, reference, target)
            self.assertEqual(shifts, {reference: (0., 0.), other: (-7., 5.)})
            self.assertEqual(set(shifts.rings), {reference, other})
            np.testing.assert_allclose(shifts.rings[other][:2], target + (-7, 5), atol=.1)
            self.assertIn(shifts.rings[other][2], [5, 6])
            self.assertEqual(catalog_motion(data, files, reference, target + 5), {})
            self.assertEqual(catalog_motion(data, files, "masked", target + (3, 5)), {})

    def test_broad_target(self):
        from app.lco_registration import _target, _broad_target
        from io import BytesIO

        v, u = np.mgrid[-40:41, -40:41]
        sky = np.random.default_rng(19).normal(400, 4, v.shape)
        gaussian = 3000 * np.exp(-.5 * ((u - .1)**2 + ((v - .28) / 1.2)**2) / 9)
        image = sky + gaussian
        coordinate = np.array([40.1, 40.28])
        central = image[36:45, 36:45]
        self.assertLess(central.max() - np.median(central), 3 * np.median(np.abs(central - np.median(central))))

        def observation(signal=image, mask=None, neighbor=None, limit=45000):
            science = fits.ImageHDU(signal, name="SCI")
            science.header["SATURATE"] = 50000
            if limit is not None:
                science.header["MAXLIN"] = limit
            points = [coordinate] if neighbor is None else [coordinate, neighbor]
            catalog = fits.BinTableHDU.from_columns([fits.Column(name=key, format="D", array=np.asarray(points)[:,i]+1)
                                                     for i, key in enumerate(["xwin", "ywin"])], name="CAT")
            bpm = np.zeros(signal.shape, dtype="u1") if mask is None else mask.astype("u1")
            buffer = BytesIO()
            fits.HDUList([fits.PrimaryHDU(), science, fits.ImageHDU(bpm, name="BPM"), catalog]).writeto(buffer)
            buffer.seek(0)
            opened = fits.open(buffer, memmap=False)
            self.addCleanup(opened.close)
            return opened

        good = observation()
        self.assertTrue(_broad_target(good, coordinate))
        points = np.array([coordinate])
        np.testing.assert_array_equal(_target(good, points, [40, 40], 1.5), coordinate)
        self.assertIsNone(_target(good, points, [43, 40], 1.5))
        self.assertIsNone(_target(good, np.array([coordinate, [43, 40]]), [40, 40], 1.5))
        self.assertFalse(_broad_target(good, [5, 20]))
        for bad in (observation(mask=(u**2 + v**2 == 49)), observation(mask=(u**2 + v**2 > 250)),
                    observation(neighbor=[55, 40]), observation(limit=3000), observation(limit=None),
                    observation(sky), observation(sky + .005 * gaussian), observation(np.roll(image, 2, axis=1)),
                    observation(image + 10000 * (u*u + v*v == 1)), observation(np.where(u == 5, np.nan, image)),
                    observation(sky + 3000 * np.exp(-.5 * (u*u/16 + v*v)))):
            self.assertFalse(_broad_target(bad, coordinate))

    def test_verified_ring_fit(self):
        from app import exotic_process
        from app.exotic_centroids import reference_target_fitter
        from app.lco_registration import CatalogMotion
        from exotic.plate_status import PlateStatus

        files = ["000000.fits", "000001.fits"]
        status = PlateStatus(lambda *args, **kwargs: None)
        status.initializeFilenames(files)
        status.setCurrentFilename(files[0])
        original = reference_target_fitter(files[0]).__wrapped__
        make_fit = exotic_process.guarded_centroid
        mesh = original.__globals__["mesh_box"]
        normal = make_fit(original, mesh, status)
        y, x = np.mgrid[-40:41, -40:41]
        image = 40. + 5000. * np.exp(-(np.hypot(x, y) - 6)**2 / 4.)
        before = image.copy()
        pos = [40, 40]
        baseline = normal(image, pos, 0)
        self.assertLess(baseline[2], 20)
        motion = CatalogMotion()
        motion[files[0]] = (0., 0.)
        motion.rings[files[0]] = (40., 40., 6)
        with use_lco_motion(motion):
            fit = exotic_process.guarded_centroid(original, mesh, status)
            result = fit(image, pos, 0)
            self.assertGreater(result[2], 2500)
            np.testing.assert_allclose(result[3:5], [6.2, 6.2], atol=.1)
            np.testing.assert_array_equal(result[:2], baseline[:2])
            np.testing.assert_array_equal(fit(image, pos, 1), baseline)
            for invalid in (image * 0 + 40, image + 5000 * np.exp(-(x*x+y*y)/8), np.roll(image, 6, axis=1),
                            np.where(x*x+y*y < 4, np.nan, image)):
                self.assertTrue(np.isnan(fit(invalid, pos, 0)).all())
            self.assertTrue(np.isnan(fit(image, [46, 40], 0)).all())
            status.setCurrentFilename(files[1])
            np.testing.assert_array_equal(fit(image, pos, 0), baseline)
            np.testing.assert_array_equal(image, before)
        self.assertIs(exotic_process.guarded_centroid, make_fit)
        self.assertIsNotNone(exotic_process.lost_target([True] * 44 + [False] * 16, 239))

    def test_reduction_adapter(self):
        from app import exotic_fitting, exotic_process
        old = exotic_fitting.register
        alignment = exotic_process.accelerated_alignment
        namespace = {"search_wcs": lambda name: "original"}
        first = dict(ORIGIN="LCOGT", RLEVEL=91, WCSERR=0)
        current = dict(first, WCSERR=4)
        images = np.zeros((2, 32, 32))
        with use_lco_motion({"000001.fits": (49.5, -20)}):
            with exotic_process.accelerated_alignment(namespace):
                self.assertIsNone(namespace["search_wcs"]("science-input/000001.fits"))
                self.assertEqual(namespace["search_wcs"]("000002.fits"), "original")
                def apply(name, header):
                    return exotic_fitting.register(lambda *_: "original", images, name, first, header, 5, 6, [])
                transform = apply("000001.fits", current)
                np.testing.assert_allclose(transform([[300, 370], [800, 1000]]), [[349.5, 350], [849.5, 980]])
                self.assertEqual(apply("000002.fits", current), "original")
                self.assertEqual(apply("000001.fits", first), "original")
            self.assertEqual(namespace["search_wcs"]("000001.fits"), "original")
        with use_lco_motion({"000000.fits": (0, 0), "000001.fits": (12, -2)}):
            with exotic_process.accelerated_alignment(namespace):
                self.assertFalse(namespace["search_wcs"]("science-input/000000.fits").is_celestial)
                self.assertFalse(namespace["search_wcs"]("science-input/000001.fits").is_celestial)
                transform = exotic_fitting.register(lambda *_: None, images, "000001.fits", current, current, 5, 6, [])
                np.testing.assert_allclose(transform([[67, 70]]), [[79, 68]])
        self.assertEqual(namespace["search_wcs"]("000000.fits"), "original")
        self.assertIs(exotic_fitting.register, old)
        self.assertIs(exotic_process.accelerated_alignment, alignment)


if __name__ == "__main__":
    unittest.main()
