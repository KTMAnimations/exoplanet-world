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
        self.assertIs(exotic_fitting.register, old)
        self.assertIs(exotic_process.accelerated_alignment, alignment)


if __name__ == "__main__":
    unittest.main()
