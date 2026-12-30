"""isolate checksum reads from concurrent decodes"""
from concurrent.futures import ThreadPoolExecutor
import io
from threading import Event
import unittest
from unittest.mock import patch

import numpy as np
from astropy.io import fits
from astropy.io.fits.hdu.base import _BaseHDU

from app.noirlab import DamagedImage, verify_checksums


def original(checksum=True):
    data = np.arange(128 * 128, dtype=np.int16).reshape(128, 128)
    target = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(data)]).writeto(target, checksum=checksum)
    return target.getvalue()


class ChecksumTests(unittest.TestCase):
    def test_overlapping_validation_never_disables_image_decoding(self):
        data = original()
        entered, resume = Event(), Event()
        read = _BaseHDU.readfrom

        def pause(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                self.assertTrue(resume.wait(5))
            return read(*args, **kwargs)

        with patch.object(_BaseHDU, "readfrom", side_effect=pause), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(verify_checksums, data)
            try:
                self.assertTrue(entered.wait(5))
                with fits.open(io.BytesIO(data)) as hdus:
                    self.assertIsInstance(hdus[1], fits.CompImageHDU)
                    self.assertEqual(hdus[1].data.shape, (128, 128))
            finally:
                resume.set()
            pending.result()

    def test_detects_stored_table_damage_without_decoding_pixels(self):
        data = original()
        verify_checksums(data)
        verify_checksums(original(checksum=False))
        with fits.open(io.BytesIO(data)) as hdus:
            offset = hdus[1].fileinfo()["datLoc"]
        damaged = bytearray(data)
        damaged[offset + 30] ^= 1
        with self.assertRaises(DamagedImage):
            verify_checksums(bytes(damaged))
