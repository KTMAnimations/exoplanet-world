import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
from astropy.io import fits

from app.color_camera import bayer_pattern, color_review, identification_pixels
from app.reference_context import review_revision


class ColorCameraTests(unittest.TestCase):
    def test_supported_patterns_and_offsets(self):
        self.assertIsNone(bayer_pattern(fits.Header()))
        self.assertEqual(bayer_pattern(fits.Header({"BAYERPAT": "rggb"})), "RGGB")
        self.assertEqual(bayer_pattern(fits.Header({"BAYERPAT": "RGGB", "XBAYROFF": 1})), "GRBG")
        self.assertEqual(bayer_pattern(fits.Header({"BAYERPAT": "RGGB", "YBAYROFF": 1})), "GBRG")
        with self.assertRaises(ValueError):
            bayer_pattern(fits.Header({"BAYERPAT": "XTRANS"}))

    @unittest.skipUnless(importlib.util.find_spec("colour_demosaicing"), "EXOTIC color library is installed in CI")
    def test_green_previews_keep_geometry_float_precision_and_original_pixels(self):
        raw = np.arange(100, dtype=np.uint16).reshape(10,10)
        original = raw.copy()
        header = fits.Header({"BAYERPAT": "RGGB"})
        green = identification_pixels(raw, header)
        self.assertEqual(green.shape, raw.shape)
        self.assertEqual(green.dtype, np.float64)
        np.testing.assert_array_equal(raw, original)
        self.assertEqual(header["BAYERPAT"], "RGGB")

    def test_legacy_color_metadata_invalidates_mosaic_guides_without_touching_fits(self):
        with tempfile.TemporaryDirectory() as temporary:
            dataset = Path(temporary) / "dataset"
            dataset.mkdir()
            file = dataset / "image.fits"
            fits.writeto(file, np.ones((20,30)), fits.Header({"BAYERPAT": "RGGB"}))
            before = file.read_bytes()
            review = {"frames": [{"path": file.name, "width": 30, "height": 20, "error": None}]}
            enriched = color_review(dataset, review)
            self.assertEqual(enriched["frames"][0]["bayer_pattern"], "RGGB")
            self.assertNotEqual(review_revision(review), review_revision(enriched))
            self.assertEqual(file.read_bytes(), before)
            self.assertEqual(color_review(dataset, review), enriched)

    @unittest.skipUnless(importlib.util.find_spec("colour_demosaicing"), "EXOTIC color library is installed in CI")
    def test_exotic_staging_keeps_raw_mosaics_and_enables_native_green_processing(self):
        import zipfile
        from app.inspector import prepare_observation
        from app.models import ReductionSelection
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            file = root / "raw.fits"
            fits.writeto(file, np.arange(10000,dtype=np.uint16).reshape(100,100), fits.Header({"BAYERPAT": "RGGB", "DATE-OBS": "2021-01-01T00:00:00", "EXPTIME": 60}))
            original = file.read_bytes()
            archive = root / "input.zip"
            with zipfile.ZipFile(archive,"w") as bundle:
                bundle.write(file,"raw.fits")
            selection = ReductionSelection(reference_frame="raw.fits", target=(50,50), comparisons=[(70,70)], planet_name="WASP-12 b", pixel_binning="1x1", filter_name="V", latitude=30, longitude=-110, elevation=1000)
            with self.assertRaisesRegex(ValueError,"Confirm green-channel"):
                prepare_observation(archive=archive, dataset=root/"dataset", output=root/"output", observer_code="TEST", selection=selection)
            result = prepare_observation(archive=archive, dataset=root/"dataset", output=root/"output", observer_code="TEST", selection=selection.model_copy(update={"green_channel_confirmed": True}))
            inits = json.loads(Path(result.initialization_path).read_text())
            self.assertEqual(inits["user_info"]["Demosaic Format"], "RGGB")
            self.assertEqual(inits["user_info"]["Demosaic Output"], "green")
            np.testing.assert_array_equal(fits.getdata(root/"science-input"/"000000.fits"), fits.getdata(file))
            self.assertEqual((root/"dataset"/"raw.fits").read_bytes(), original)
            self.assertEqual(fits.getheader(root/"science-input"/"000000.fits")["TIMEPIXR"], .5)
