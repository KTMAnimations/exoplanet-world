"""check independent field and target motion"""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from astropy.io import fits

services = Path(__file__).resolve().parents[1] / "services"
sys.path[:0] = [str(services / name) for name in ("browser_runner", "worker")]
from engine import aligned_lco_frames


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
            self.assertEqual(aligned_lco_frames(dataset, files, reference, target), ["moved"])
            self.assertEqual(aligned_lco_frames(dataset, files, "moved", target), [])
            self.assertEqual(aligned_lco_frames(dataset, files, reference, (434, 435)), [])


if __name__ == "__main__":
    unittest.main()
