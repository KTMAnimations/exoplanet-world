import unittest
from astropy.io import fits
from astropy.wcs import WCS
from app.image_scale import image_scale


class ImageScaleTests(unittest.TestCase):
    def test_valid_header_values_take_precedence_and_invalid_values_are_not_invented(self):
        self.assertEqual(image_scale(fits.Header({'IM_SCALE': 1.2, 'PIXSCALE': 3.})), 1.2)
        for value in (None, True, 'nan', -1, 0, 'unknown', 1001):
            self.assertIsNone(image_scale(fits.Header({'IM_SCALE': value})))
        self.assertEqual(image_scale(fits.Header({'IM_SCALE': 'unknown', 'SECPIX': 2.4})), 2.4)

    def test_celestial_wcs_supplies_the_same_scale_for_browser_and_server_initialization(self):
        wcs = WCS(naxis=2)
        wcs.wcs.crpix = [50, 50]; wcs.wcs.cdelt = [-1.2 / 3600, 1.2 / 3600]
        wcs.wcs.crval = [120, 30]; wcs.wcs.ctype = ['RA---TAN', 'DEC--TAN']
        self.assertAlmostEqual(image_scale(wcs.to_header()), 1.2)
        self.assertIsNone(image_scale(fits.Header()))
