"""disk storage checks for calibration groups"""
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
import gc
import weakref

from astropy.io import fits
import numpy as np

from app.calibration import CalibrationSession
from app.calibration_storage import CalibrationImages
from astropy.nddata import CCDData, StdDevUncertainty


def calibration_fixture(root, bias=True, *, flats=True):
    dataset = root / 'dataset'
    rng = np.random.default_rng(20261023)
    header = fits.Header({'OBJECT': 'Storage regression', 'EXPTIME': 120., 'FILTER': 'V',
                          'XBINNING': 1, 'YBINNING': 1, 'CCD-TEMP': -10.})
    for kind, count, base, exposure in [('science', 1, 2300., 120.), ('biases', 5 if bias else 0, 110., .001),
                                        ('darks', 6, 170., 120.), ('flats', 5 if flats else 0, 12000., 1.)]:
        (dataset / kind).mkdir(parents=True, exist_ok=True)
        for index in range(count):
            pixels = (base + rng.normal(size=(17, 19)) * (7 + index)).astype(np.float32)
            pixels[0, index % 19] = np.nan
            current = header.copy(); current['EXPTIME'] = exposure
            if kind != 'science': current['IMAGETYP'] = {'biases': 'Bias Frame', 'darks': 'Dark Frame', 'flats': 'Flat Field'}[kind]
            fits.writeto(dataset / kind / f'{index}.fits', pixels, current)
    return dataset


def digest(array):
    return None if array is None else hashlib.sha256(np.asarray(array, dtype='<f8').tobytes()).hexdigest()


def regression(root, bias):
    dataset = calibration_fixture(root, bias)
    calibrated, _, report, masters = CalibrationSession(dataset).calibrate({'reference_file': 'science/0.fits', 'revision': 'fixture'})
    return dict(calibrated=digest(calibrated), report=report, masters={name: dict(data=digest(master.data),
        mask=digest(master.mask), uncertainty=digest(master.uncertainty.array) if master.uncertainty else None,
        meta=dict(master.meta), unit=str(master.unit)) for name, master in masters.items()})


class CalibrationStorageTests(unittest.TestCase):
    def test_browser_single_valid_average_matches_ccdproc_including_signed_zero(self):
        import ccdproc
        values = np.array([[-0., 0., -5.1], [12., 45., 9.3]])
        image = CCDData(values.copy(), unit="adu", mask=np.zeros_like(values, dtype=bool), meta={"FILTER": "V"})
        expected = ccdproc.Combiner([image]).average_combine()
        with CalibrationImages(None, browser_stack=True) as storage, \
                patch("ccdproc.Combiner", side_effect=AssertionError("unexpected combination")):
            actual = storage.average(iter([image]))
        self.assertEqual(actual.data.tobytes(), expected.data.tobytes())
        np.testing.assert_array_equal(actual.mask, expected.mask)
        self.assertEqual(actual.meta, image.meta)
        self.assertFalse(np.shares_memory(actual.data, image.data))
        self.assertFalse(np.shares_memory(actual.mask, image.mask))

    def test_uint16_subtraction_promotes_before_correction(self):
        from app.calibration import _science_pixels
        values = np.array([[0, 1, 65535], [32768, 5, 10]], dtype=np.uint16)
        bias = CCDData(np.full(values.shape, 110.), mask=values == 5, unit="adu")
        dark = CCDData(np.full(values.shape, .125), mask=values == 10, unit="adu")
        flat = CCDData(np.full(values.shape, 1.3), mask=values == 32768, unit="adu")
        actual = _science_pixels(values, bias, dark, 17., flat)
        expected = (values.astype(float) - 110. - .125 * 17.) / 1.3
        expected[1, :] = np.nan
        self.assertEqual(actual.tobytes(), expected.tobytes())

    def test_browser_stack_matches_native_pixels_masks_and_reports(self):
        for bias in (False, True):
            with self.subTest(bias=bias), tempfile.TemporaryDirectory() as temporary:
                dataset = calibration_fixture(Path(temporary), bias)
                reference = {"reference_file": "science/0.fits", "revision": "fixture"}
                expected, _, report, masters = CalibrationSession(dataset).calibrate(reference)
                with patch("app.calibration.sys", SimpleNamespace(platform="emscripten")), \
                        patch("app.calibration_storage.STRIP_ROWS", 5), \
                        patch("ccdproc.combine", side_effect=AssertionError("unexpected disk stack")):
                    session = CalibrationSession(dataset)
                    result, _, actual_report, actual = session.calibrate(reference)
                self.assertEqual(result.tobytes(), expected.tobytes())
                self.assertEqual(actual_report, report)
                for name, image in actual.items():
                    self.assertEqual(image.data.tobytes(), masters[name].data.tobytes())
                    np.testing.assert_array_equal(image.mask, masters[name].mask)
                    self.assertIsNone(image.uncertainty)
                self.assertEqual(session.read.cache_info().currsize, 0)

    def test_science_strips_match_ccdproc_without_changing_inputs(self):
        import astropy.units as u
        import ccdproc
        from app.calibration import _science_pixels
        rng = np.random.default_rng(104)
        shape = (263, 61)
        values = rng.normal(1300., 21., shape)
        values[128, 12] = np.inf
        values[129, 23] = np.nan
        science = CCDData(values.copy(), unit=u.adu, mask=~np.isfinite(values))
        def master(level):
            return CCDData(rng.normal(level, 1., shape), unit=u.adu, mask=rng.random(shape) < .01,
                           uncertainty=StdDevUncertainty(rng.random(shape)))
        bias, dark, flat = master(105.), master(7.), master(12000.)
        flat.data[flat.mask] = np.nan
        normalization = float(np.mean(flat.data[~flat.mask]))
        inputs = [values, bias.data, dark.data, flat.data]
        originals = [array.tobytes() for array in inputs]
        expected = ccdproc.subtract_bias(science, bias)
        expected = ccdproc.subtract_dark(expected, dark, data_exposure=57.3*u.s, dark_exposure=1*u.s, scale=True)
        expected = ccdproc.flat_correct(expected, flat, norm_value=normalization)
        expected.data[expected.mask] = np.nan
        result = _science_pixels(values, bias, dark, 57.3, flat.divide(normalization))
        self.assertEqual(result.tobytes(), expected.data.tobytes())
        self.assertEqual(originals, [array.tobytes() for array in inputs])

    def test_decoded_frame_matches_saved_product_and_releases_masters(self):
        from app.calibration import read_image
        with tempfile.TemporaryDirectory() as temporary:
            dataset = calibration_fixture(Path(temporary))
            session = CalibrationSession(dataset)
            decoded = []
            path, report = session.prepare({'reference_file': 'science/0.fits', 'revision': 'fixture'}, decoded=decoded)
            self.assertTrue(report["applied"])
            pixels, header = decoded.pop()
            stored, saved_header = read_image(path, calibrated=True)
            np.testing.assert_array_equal(pixels, stored)
            self.assertEqual(header, saved_header)
            master = weakref.ref(session._masters[1]["bias"])
            session.release_images()
            self.assertIsNone(master())
            self.assertEqual(session.read.cache_info().currsize, 0)
            instance = weakref.ref(session)
            del session
            self.assertIsNone(instance())

    def test_flats_that_share_darks_build_their_dark_master_once(self):
        averaged = []
        original = CalibrationImages.average
        def counting(images, frames):
            frames = list(frames)
            averaged.append(len(frames))
            return original(images, frames)
        with tempfile.TemporaryDirectory() as temporary:
            dataset = calibration_fixture(Path(temporary))
            try:
                CalibrationImages.average = counting
                CalibrationSession(dataset).calibrate({'reference_file': 'science/0.fits', 'revision': 'fixture'})
            finally:
                CalibrationImages.average = original
        #dark master shared across all flats
        self.assertEqual(averaged, [5, 6, 5])

    def test_unscaled_raw_dark_is_immutable_and_shared_for_identical_groups(self):
        for platform in ("linux", "emscripten"):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as temporary, \
                    patch("app.calibration.sys", SimpleNamespace(platform=platform)):
                dataset = calibration_fixture(Path(temporary), bias=False, flats=False)
                data, header = fits.getdata(dataset / "science/0.fits", header=True)
                fits.writeto(dataset / "science/1.fits", data + 42., header)
                session = CalibrationSession(dataset)
                inputs = [dict(reference_file=f"science/{index}.fits", revision="fixture") for index in range(2)]
                expected, _, report, masters = CalibrationSession(dataset).calibrate(inputs[1])
                first = session.calibrate(inputs[0])[3]["dark"]
                with patch.object(CalibrationImages, "average", side_effect=AssertionError):
                    actual, _, updated, reused = session.calibrate(inputs[1])
                    stored, saved = session.prepare(inputs[1])
                self.assertEqual(actual.tobytes(), expected.tobytes())
                self.assertEqual(report, updated)
                self.assertEqual(saved["applied"], ["dark"])
                np.testing.assert_array_equal(fits.getdata(stored), expected)
                self.assertIs(reused["dark"], first)
                self.assertEqual(first.data.tobytes(), masters["dark"].data.tobytes())
                self.assertEqual(first.mask.tobytes(), masters["dark"].mask.tobytes())
                self.assertFalse(first.data.flags.writeable)
                self.assertFalse(first.mask.flags.writeable)
                if platform == "linux":
                    self.assertFalse(first.uncertainty.array.flags.writeable)
                    self.assertEqual(first.uncertainty.array.tobytes(), masters["dark"].uncertainty.array.tobytes())
                self.assertEqual(session.read.cache_info().currsize, 0)
                retained = weakref.ref(first)
                del first, reused
                session.release_images()
                self.assertIsNone(retained())

    def test_changed_raw_dark_cannot_reuse_combination_with_restored_mtime(self):
        for platform in ("linux", "emscripten"):
            runtime = SimpleNamespace(platform=platform)
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as temporary, \
                    patch("app.file_integrity_receipts.sys", runtime), patch("app.calibration.sys", runtime):
                dataset = calibration_fixture(Path(temporary), bias=False, flats=False)
                ref = dict(reference_file="science/0.fits", revision="fixture")
                session = CalibrationSession(dataset)
                before = session.calibrate(ref)[0]
                file = dataset / "darks/0.fits"
                stamp = file.stat()
                with fits.open(file, mode="update") as dark:
                    dark[0].data[4, 5] += 60.
                os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                with self.assertRaisesRegex(ValueError, "Calibration inputs changed"):
                    session.calibrate(ref)
                self.assertIsNone(session._masters)
                expected = CalibrationSession(dataset).calibrate(ref)[0]
                self.assertNotEqual(before[4, 5], expected[4, 5])
                np.testing.assert_array_equal(session.calibrate(ref)[0], expected)

    def test_unscaled_dark_switches_groups_for_temperature_and_exposure(self):
        with tempfile.TemporaryDirectory() as temporary:
            dataset = calibration_fixture(Path(temporary), bias=False, flats=False)
            data, header = fits.getdata(dataset / "science/0.fits", header=True)
            for index, (temperature, exposure) in enumerate(((-15., 120.), (-15., 60.), (-10., 1.)), 1):
                header["CCD-TEMP"], header["EXPTIME"] = temperature, exposure
                fits.writeto(dataset / f"science/{index}.fits", data, header)
                if index < 3:
                    with fits.open(dataset / f"darks/{index}.fits", mode="update") as dark:
                        dark[0].header["CCD-TEMP"] = temperature
                        dark[0].header["EXPTIME"] = exposure
            session = CalibrationSession(dataset)
            for index, count in ((0, 4), (1, 1), (2, 1), (3, 0), (0, 4)):
                ref = dict(reference_file=f"science/{index}.fits", revision="fixture")
                actual, _, report, masters = session.calibrate(ref)
                expected = CalibrationSession(dataset).calibrate(ref)[0]
                self.assertEqual(actual.tobytes(), expected.tobytes())
                self.assertEqual(report["counts"]["dark"], count)
                self.assertEqual(report["applied"], ["dark"] if count else [])
                self.assertEqual("dark" in masters, bool(count))

    def test_single_input_average_matches_disk_combination(self):
        data = np.arange(259*29, dtype=float).reshape(259, 29)
        data[128, 1] = np.nan
        image = CCDData(data, unit="adu", mask=~np.isfinite(data) | (data < 3),
                        uncertainty=StdDevUncertainty(np.ones_like(data)), meta={"filter": "V"})
        with tempfile.TemporaryDirectory() as temporary, CalibrationImages(temporary) as storage:
            actual = storage.average([image])
            self.assertEqual(storage.count, 0)
            expected = storage.average([storage.save(image)])
        for field in ("data", "mask", "meta", "unit"):
            np.testing.assert_equal(getattr(actual, field), getattr(expected, field))
        np.testing.assert_array_equal(actual.uncertainty.array, expected.uncertainty.array)

    def test_strips_preserve_full_frame_results(self):
        for bias in (False, True):
            with self.subTest(bias=bias), tempfile.TemporaryDirectory() as temporary:
                expected = regression(Path(temporary) / "whole", bias)
                with patch("app.calibration_storage.STRIP_THRESHOLD", 1), patch("app.calibration_storage.STRIP_ROWS", 5):
                    self.assertEqual(regression(Path(temporary) / "strips", bias), expected)

    def test_large_groups_do_not_retain_processed_image_arrays_and_match_ccdproc_exactly(self):
        import ccdproc
        from astropy.wcs import WCS
        rng = np.random.default_rng(1143)
        arrays = [rng.normal(size=(31, 37)) for _ in range(73)]
        coordinates = WCS(naxis=2)
        coordinates.wcs.crpix = [18., 15.]
        coordinates.wcs.crval = [15., 20.]
        coordinates.wcs.cdelt = [-.001, .001]
        coordinates.wcs.ctype = ['RA---TAN', 'DEC--TAN']

        def image(data):
            return CCDData(data.copy(), unit='adu', mask=data < -2,
                           uncertainty=StdDevUncertainty(np.abs(data) / 10), wcs=coordinates.deepcopy())

        expected = ccdproc.combine([image(data) for data in arrays], method='average', mem_limit=128 * 1024**2)
        seen, retained = [], []

        def inputs():
            for data in arrays:
                gc.collect()
                retained.append(sum(reference() is not None for reference in seen))
                value = image(data)
                seen.append(weakref.ref(value))
                yield value

        with tempfile.TemporaryDirectory() as temporary:
            with CalibrationImages(temporary) as storage:
                actual = storage.average(inputs())
                self.assertEqual(storage.count, len(arrays))
            self.assertEqual(list((Path(temporary) / 'calibration-input').iterdir()), [])
        self.assertLessEqual(max(retained), 2)
        np.testing.assert_array_equal(actual.data, expected.data)
        np.testing.assert_array_equal(actual.mask, expected.mask)
        np.testing.assert_array_equal(actual.uncertainty.array, expected.uncertainty.array)
        self.assertEqual(actual.meta, expected.meta)
        self.assertEqual(actual.wcs.to_header_string(), expected.wcs.to_header_string())
        self.assertEqual(actual.unit, expected.unit)

    def test_calibration_matches_the_pre_storage_reference_for_bias_dark_flat_masks_and_uncertainties(self):
        expected = json.loads((Path(__file__).parent / 'fixtures/calibration-storage-reference.json').read_text())
        for bias in (False, True):
            with self.subTest(bias=bias), tempfile.TemporaryDirectory() as temporary:
                actual = regression(Path(temporary), bias)
                #normalize tuple metadata like reference json
                self.assertEqual(json.loads(json.dumps(actual)), expected[str(bias)])
