import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.calibration import read_image, calibration_inventory
from app.frame_checks import image_statistics
from app.image_preview_cache import preview_cache_path
from app.preview import _image_preview, _encoded_pixels, warm_lco_preview, frame_pixels


class PreviewCacheTests(unittest.TestCase):
    def test_lossless_transport_preserves_all_bits_and_falls_back_for_extra_precision(self):
        cases = [
            (np.array([0., -0., 12345.125, -12.375, np.nan, np.inf]).reshape(2, 3), 'float32-le'),
            (np.array([1., np.nextafter(1., 2.)]).reshape(1, 2), 'float64-le'),
            (np.array([0x7ff8000000000001], dtype='<u8').view('<f8').reshape(1, 1), 'float64-le'),
            (np.array([1e100, 1e-100]).reshape(1, 2), 'float64-le'),
        ]
        for data, encoding in cases:
            for source in (data, data.astype('>f8'), data[:, ::-1]):
                with self.subTest(encoding=encoding, dtype=source.dtype):
                    payload = _encoded_pixels(source)
                    self.assertEqual(payload['dtype'], encoding)
                    result = np.frombuffer(base64.b64decode(payload['data']), dtype='<f4' if encoding == 'float32-le' else '<f8').astype('<f8')
                    self.assertEqual(result.tobytes(), source.astype('<f8').tobytes())

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.file = self.root / "image.fits"
        self.cache = self.root / "preview-calibration"
        self.data = np.random.default_rng(3).normal(100, 5, (40, 40))
        self.data[2, 3] = np.nan
        fits.writeto(self.file, self.data)

    def test_cached_overviews_skip_fits_decoding_and_full_detail_always_reads_original(self):
        original = self.file.read_bytes()
        with patch('app.preview.read_image', wraps=read_image) as read:
            first = _image_preview(self.file, max_size=20, cache_root=self.cache)
            again = _image_preview(self.file, max_size=20, cache_root=self.cache)
            self.assertEqual(first, again)
            self.assertEqual(read.call_count, 1)
            full = _image_preview(self.file, cache_root=self.cache)
            self.assertEqual(read.call_count, 2)
        pixels = np.frombuffer(base64.b64decode(full["pixels"]["data"]), dtype="<f8").reshape(self.data.shape)
        np.testing.assert_array_equal(pixels, self.data)
        self.assertEqual(self.file.read_bytes(), original)

    def test_changed_sources_and_pixel_views_do_not_reuse_an_overview(self):
        first = _image_preview(self.file, max_size=20, cache_root=self.cache)
        with patch('app.preview.read_image', wraps=read_image) as read:
            _image_preview(self.file, calibrated=True, max_size=20, cache_root=self.cache)
            self.assertEqual(read.call_count, 1)
            fits.writeto(self.file, self.data + 1000, overwrite=True)
            changed = _image_preview(self.file, max_size=20, cache_root=self.cache)
            self.assertEqual(read.call_count, 2)
        self.assertNotEqual(first['auto_limits'], changed['auto_limits'])

    def test_corrupt_or_unwritable_cache_is_disposable(self):
        path = preview_cache_path(self.cache, self.file, False, 20)
        path.parent.mkdir(parents=True)
        path.write_bytes(b'not gzip')
        with patch('app.image_preview_cache.require_space', side_effect=OSError('storage reserve')):
            result = _image_preview(self.file, max_size=20, cache_root=self.cache)
        self.assertEqual(result['width'], 20)
        self.assertEqual(path.read_bytes(), b'not gzip')
        self.assertEqual(list(path.parent.glob('*.tmp')), [])

    def test_full_detail_reuses_original_statistics_but_still_reads_exact_source_pixels(self):
        expected = _image_preview(self.file)
        _image_preview(self.file, max_size=512, cache_root=self.cache)
        with patch('app.preview._image_statistics', side_effect=AssertionError('Repeated statistics')), \
             patch('app.preview.auto_display_limits', side_effect=AssertionError('Repeated display limits')), \
             patch('app.preview.read_image', wraps=read_image) as read:
            actual = _image_preview(self.file, cache_root=self.cache)
        self.assertEqual(actual, expected)
        self.assertEqual(read.call_count, 1)
        fits.writeto(self.file, self.data + 150, overwrite=True)
        changed = _image_preview(self.file, cache_root=self.cache)
        self.assertNotEqual(changed['auto_limits'], expected['auto_limits'])
        self.assertEqual(changed, _image_preview(self.file))

    def test_source_change_during_decode_does_not_reuse_old_statistics(self):
        _image_preview(self.file, max_size=512, cache_root=self.cache)
        def replace(file, **kwargs):
            fits.writeto(file, self.data + 100, overwrite=True)
            return read_image(file, **kwargs)
        with patch('app.preview.read_image', side_effect=replace):
            changed = _image_preview(self.file, cache_root=self.cache)
        self.assertEqual(changed, _image_preview(self.file))

    def test_lco_background_warming_keeps_the_bpm_mask_and_full_image_display_limits(self):
        header = fits.Header({'ORIGIN':'LCOGT','RLEVEL':91,'L1IDBIAS':'bias','L1IDFLAT':'flat'})
        mask = np.zeros(self.data.shape, dtype=np.uint8)
        mask[5, 6] = 8
        fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(self.data, header, name='SCI'),
                      fits.CompImageHDU(mask, name='BPM')]).writeto(self.file, overwrite=True)
        pixels, header = read_image(self.file, calibrated=True)
        uncached = _image_preview(self.file, calibrated=True, max_size=512)
        warm_lco_preview(self.file, self.cache, pixels, header, image_statistics(pixels))
        with patch('app.preview.read_image', side_effect=AssertionError('Must use the prepared overview')):
            cached = _image_preview(self.file, calibrated=True, max_size=512, cache_root=self.cache)
        self.assertEqual(cached, uncached)
        decoded = np.frombuffer(base64.b64decode(cached['pixels']['data']), dtype='<f4').reshape(self.data.shape)
        self.assertTrue(np.isnan(decoded[5, 6]))

    def test_native_raw_reference_does_not_scan_other_frames_and_keeps_exact_pixels(self):
        dataset = self.root / 'dataset'; dataset.mkdir()
        source = dataset / 'science.fits.fz'
        header = fits.Header({'ORIGIN': 'LCOGT', 'RLEVEL': 91, 'L1IDBIAS': 'bias', 'L1IDFLAT': 'flat'})
        mask = np.zeros(self.data.shape, dtype=np.uint8); mask[5, 6] = 8
        fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(self.data, header, name='SCI'),
                      fits.CompImageHDU(mask, name='BPM')]).writeto(source)
        reference = {'reference_file': source.name, 'revision': 'a' * 64, 'files': [source.name]}
        original = source.read_bytes()
        baseline = frame_pixels(dataset, reference)
        (self.root / 'lco-source.json').write_text('{}')
        (dataset / 'lco-provenance.json').write_text('{}')
        with patch.object(Path, 'rglob', side_effect=AssertionError('Preview must not scan the science sequence')), \
             patch('app.calibration._kind', side_effect=AssertionError('No raw calibration classification for native LCO')):
            actual = frame_pixels(dataset, reference)
        self.assertEqual(actual, baseline)
        self.assertEqual(source.read_bytes(), original)
        pixels = np.frombuffer(base64.b64decode(actual["pixels"]["data"]), dtype="<f8").reshape(self.data.shape)
        np.testing.assert_array_equal(pixels, read_image(source)[0])
        self.assertTrue(np.isnan(pixels[5, 6]))

    def test_an_uploaded_lco_marker_cannot_hide_raw_calibrations(self):
        dataset = self.root / 'dataset'; dataset.mkdir()
        header = fits.Header({'EXPTIME': 30., 'FILTER': 'V'})
        fits.writeto(dataset / 'science.fits', self.data, header)
        fits.writeto(dataset / 'master-bias.fits', np.ones(self.data.shape), header)
        for name in ('lco-source.json', 'lco-provenance.json'):
            (dataset / name).write_text('{}')
        reference = {'reference_file': 'science.fits', 'revision': 'a' * 64}
        self.assertEqual(calibration_inventory(dataset, reference)['counts']['bias'], 1)


if __name__ == '__main__':
    unittest.main()
