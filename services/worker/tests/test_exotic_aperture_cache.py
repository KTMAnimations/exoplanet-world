import unittest
from unittest.mock import Mock, patch
import logging
import multiprocessing
import warnings
import importlib.util
import subprocess
import sys
from pathlib import Path

import numpy as np
from photutils.aperture import CircularAperture

from app.exotic_aperture_cache import ExactApertureMasks, cached_aperture_kernel
from test_exotic_centroids import image_helpers
from test_exotic_photometry import measure_grid
from app.exotic_photometry import ParallelPhotometry


class ExactApertureReuseTests(unittest.TestCase):
    def test_installed_runtime_keeps_aperture_reuse_in_the_actual_reduction_entry(self):
        # Initialization replaces native accelerators globally. Use a fresh
        # interpreter and exercise the context used by guarded_entry itself.
        support = Path(__file__).resolve().parents[2] / 'browser_runner/browser_support.py'
        code = f'''
import runpy, sys
sys.path.insert(0, {str(Path(__file__).parent)!r})
from test_exotic_centroids import image_helpers
from test_exotic_photometry import measure_grid
from app import exotic_process
from app.exotic_aperture_cache import ExactApertureMasks
from app.exotic_background_cache import FrameBackground
support = runpy.run_path({str(support)!r})
support['install_serial_runtime']()
original = image_helpers()[0]['aperPhot']
namespace = {{'aperPhot': original}}
with exotic_process.parallel_photometry(namespace, measure_grid):
    assert isinstance(namespace['aperPhot'].__globals__['CircularAperture'], ExactApertureMasks)
    background = namespace['aperPhot'].__globals__['skybg_phot']
    assert isinstance(background, FrameBackground)
    assert background.caller_code is measure_grid.__code__
assert namespace['aperPhot'] is original
'''
        subprocess.run([sys.executable, '-c', code], check=True, capture_output=True, text=True, timeout=60)

    def setUp(self):
        self.helpers, self.status, self.messages = image_helpers()
        self.original = self.helpers["aperPhot"]
        self.cached = cached_aperture_kernel(self.original, caller_code=measure_grid.__code__)
        self.apers = np.linspace(1.5, 6, 20) * 1.5
        self.annuli = np.linspace(6, 15, 19) * 1.5

    def assert_bytes(self, actual, expected):
        actual, expected = np.asarray(actual), np.asarray(expected)
        self.assertEqual(actual.dtype, expected.dtype)
        self.assertEqual(actual.shape, expected.shape)
        self.assertEqual(actual.tobytes(), expected.tobytes())

    def test_exact_weights_bounds_and_cutouts_match_at_subpixel_positions_and_edges(self):
        factory = ExactApertureMasks(CircularAperture)
        for position in [(40., 35.), (40.123456789, 35.9999999), (.1, -.2),
                         (89.9, 79.9), (-50., -50.), (-0., 0.)]:
            for radius in [1.5, 2.123456789, 9.]:
                with self.subTest(position=position, radius=radius):
                    baseline = CircularAperture([position], radius).to_mask(method="exact")[0]
                    first = factory(positions=[position], r=radius).to_mask(method="exact")[0]
                    reused = factory(positions=[position], r=radius).to_mask(method="exact")[0]
                    self.assertIs(first, reused)
                    self.assertEqual(reused.bbox, baseline.bbox)
                    self.assert_bytes(reused.data, baseline.data)
                    for shape in [(80, 90), (37, 41), (100, 120)]:
                        pixels = np.arange(np.prod(shape), dtype=np.float64).reshape(shape)
                        actual, expected = reused.cutout(pixels), baseline.cutout(pixels)
                        if expected is None:
                            self.assertIsNone(actual)
                        else:
                            self.assert_bytes(actual, expected)

    def test_380_trials_construct_only_20_masks_without_caching_pixel_data(self):
        constructor = Mock(side_effect=CircularAperture)
        factory = ExactApertureMasks(constructor)
        for radius in self.apers:
            masks = []
            for _ in self.annuli:
                masks.append(factory(positions=[(40.2, 35.1)], r=radius).to_mask(method="exact")[0])
            self.assertTrue(all(mask is masks[0] for mask in masks))
        self.assertEqual(constructor.call_count, 20)
        first = factory(positions=[(40.2, 35.1)], r=self.apers[-1])
        pixels = np.arange(80 * 90, dtype=np.float64).reshape(80, 90)
        before = first.to_mask()[0].cutout(pixels).copy()
        pixels += 123
        self.assert_bytes(first.to_mask()[0].cutout(pixels), before + 123)
        for position, radius in [((40.2 + 1e-8, 35.1), self.apers[-1]), ((40.2, 35.1), self.apers[-1] + 1e-8)]:
            self.assertIsNot(factory(positions=[position], r=radius), first)

    def test_serial_interleaved_target_and_ten_comparisons_reuse_each_mask(self):
        constructor = Mock(side_effect=CircularAperture)
        factory = ExactApertureMasks(constructor)
        for radius in self.apers:
            for _ in self.annuli:
                for index in range(11):
                    factory(positions=[(40.2 + index, 35.1)], r=radius).to_mask()
                    self.assertLessEqual(len(factory.cache), 16)
        self.assertEqual(constructor.call_count, 20 * 11)

    def test_background_cache_uses_the_same_mode_for_ties_nans_and_infinities(self):
        rng = np.random.default_rng(19)
        for values in [rng.integers(1, 10, size=(130, 150)).astype(float),
                       rng.integers(-9, -1, size=(130, 150)).astype(float),
                       rng.normal(100, 3, size=(130, 150)),
                       np.full((130, 150), -0.)]:
            values[10:30, 20:35] = np.nan
            values[60, 70] = np.inf
            values[63, 73] = -np.inf
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', RuntimeWarning)
                expected = measure_grid(self.original, values, {0: (65.2, 58.1), 1: (78.2, 68.3)}, self.apers, self.annuli)
                actual = measure_grid(self.cached, values, {0: (65.2, 58.1), 1: (78.2, 68.3)}, self.apers, self.annuli)
            self.assert_bytes(actual, expected)

    def test_background_reuses_statistics_only_within_a_frame_in_the_pinned_caller(self):
        pixels = np.random.default_rng(8).normal(100, 3, (120, 140))
        background = self.cached.__globals__['skybg_phot']
        original_mode = background.mode
        background.mode = Mock(side_effect=original_mode)
        positions = {0: (65.2, 58.1)}
        expected = measure_grid(self.original, pixels, positions, self.apers, self.annuli)
        self.assert_bytes(measure_grid(self.cached, pixels, positions, self.apers, self.annuli), expected)
        self.assertEqual(background.mode.call_count, 0)
        self.assertTrue(background.cache)
        self.assertLessEqual(background.cache_bytes, 4 * 1024**2)
        self.assertLessEqual(len(background.cache), 1024)
        previous = background.data_ref()
        # Other callers may mutate their data: they must never see this cache.
        pixels += 50
        self.assert_bytes(self.cached(pixels, 0, 65.2, 58.1, 4., 6.),
                          self.original(pixels, 0, 65.2, 58.1, 4., 6.))
        second = pixels.copy()
        expected = measure_grid(self.original, second, positions, self.apers, self.annuli)
        self.assert_bytes(measure_grid(self.cached, second, positions, self.apers, self.annuli), expected)
        self.assertIs(background.data_ref(), second)
        self.assertIsNot(background.data_ref(), previous)

    def test_background_flux_and_full_grids_remain_bit_identical_across_frames(self):
        rng = np.random.default_rng(43)
        yy, xx = np.mgrid[:150, :170]
        pixels = rng.normal(100, 3, xx.shape)
        pixels += 3000 * np.exp(-((xx - 75.2) ** 2 + (yy - 70.1) ** 2) / 5)
        pixels += 2500 * np.exp(-((xx - 115.4) ** 2 + (yy - 95.7) ** 2) / 6)
        masked = pixels.copy()
        masked[70, 75] = np.nan
        masked[90, 110] = np.inf
        masked[95, 115] = -np.inf
        cases = [(pixels, {0: (75.2, 70.1), 1: (115.4, 95.7)}),
                 (pixels + 17, {0: (75.2, 70.1), 1: (115.4, 95.7)}),
                 (masked, {0: (75.2, 70.1), 1: (115.4, 95.7)}),
                 (pixels[:, ::-1], {0: (.2, 1.1), 1: (167.9, 148.5)}),
                 (pixels.astype(np.float32), {0: (75.2001, 70.0999)}),
                 (np.full(pixels.shape, -0.), {0: (75.2, 70.1)}),
                 (np.rint(pixels).astype(np.int16), {0: (75.2, 70.1)})]
        for index, (image, positions) in enumerate(cases):
            with self.subTest(frame=index), warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                before = image.tobytes()
                self.messages.clear()
                expected = measure_grid(self.original, image, positions, self.apers, self.annuli)
                expected_messages = self.messages.copy()
                self.messages.clear()
                actual = measure_grid(self.cached, image, positions, self.apers, self.annuli)
                self.assert_bytes(actual, expected)
                self.assertEqual(self.messages, expected_messages)
                self.assertEqual(image.tobytes(), before)

    def test_error_modes_invalid_positions_and_nonexact_masks_keep_original_behavior(self):
        pixels = np.ones((80, 90), dtype=np.float64)
        pixels[31, 36] = np.inf  # Zero-weight corner: upstream evaluates 0 * inf.
        for kernel in [self.original, self.cached]:
            with np.errstate(invalid="raise"), self.assertRaises(FloatingPointError):
                kernel(pixels, 0, 40.2, 35.1, 4., 0)
        self.assert_bytes(self.cached(pixels, 0, np.nan, 35., 4., 6.), (0, 0))
        factory = ExactApertureMasks(CircularAperture)
        for method in ["center", "subpixel"]:
            mask = factory(positions=[(40.2, 35.1)], r=4).to_mask(method=method)[0]
            baseline = CircularAperture([(40.2, 35.1)], 4).to_mask(method=method)[0]
            self.assert_bytes(mask.data, baseline.data)

    def test_original_function_and_random_state_are_unchanged(self):
        self.assertIs(self.original.__globals__["CircularAperture"], CircularAperture)
        image = np.ones((80, 90))
        state = np.random.get_state()
        self.cached(image, 0, 40.2, 35.1, 4., 6.)
        after = np.random.get_state()
        self.assertEqual(state[0], after[0])
        self.assert_bytes(state[1], after[1])
        self.assertEqual(state[2:], after[2:])

    def test_browser_serial_adapter_reuses_masks_and_restores_original_on_failure(self):
        source = Path(__file__).resolve().parents[2] / "browser_runner" / "browser_support.py"
        spec = importlib.util.spec_from_file_location("browser_serial_test", source)
        support = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(support)
        namespace = {"aperPhot": self.original}
        pixels = np.random.default_rng(8).normal(100, 3, (120, 140))
        expected = measure_grid(self.original, pixels, {0: (65.2, 58.1)}, self.apers, self.annuli)
        with self.assertRaisesRegex(RuntimeError, "stopped"):
            with support.serial_photometry(namespace, None):
                kernel = namespace["aperPhot"]
                factory = kernel.__globals__["CircularAperture"]
                factory.original = Mock(side_effect=factory.original)
                self.assert_bytes(measure_grid(kernel, pixels, {0: (65.2, 58.1)}, self.apers, self.annuli), expected)
                self.assertEqual(factory.original.call_count, 20)
                raise RuntimeError("stopped")
        self.assertIs(namespace["aperPhot"], self.original)

    def test_background_statistics_and_calls_are_identical_for_every_trial(self):
        from types import FunctionType
        from functools import wraps
        pixels = np.random.default_rng(8).normal(100, 3, (120, 140))
        sky = self.helpers["skybg_phot"]
        traces = []
        for kernel in [self.original, self.cached]:
            trace = []

            @wraps(sky)
            def background(*args, **kwargs):
                result = sky(*args, **kwargs)
                trace.append((*args[1:], *result))
                return result

            instrumented = FunctionType(kernel.__code__, {**kernel.__globals__, "skybg_phot": background},
                                        kernel.__name__, kernel.__defaults__, kernel.__closure__)
            measure_grid(instrumented, pixels, {0: (65.2, 58.1)}, self.apers, self.annuli)
            traces.append(np.asarray(trace))
        self.assertEqual(len(traces[0]), 380)
        self.assert_bytes(traces[1], traces[0])  # Includes sky level, scatter and pixel count.

    def test_default_worker_reuses_20_masks_for_380_original_trials(self):
        from app import exotic_photometry
        pixels = np.random.default_rng(7).normal(100, 3, (120, 140))
        raw = multiprocessing.get_context("spawn").RawArray("d", pixels.size)
        np.copyto(np.frombuffer(raw, dtype=np.float64).reshape(pixels.shape), pixels)
        with patch.multiple(exotic_photometry, _worker_pixels=None, _worker_kernel=None,
                            _worker_events=None):
            exotic_photometry._initialize(raw, pixels.shape)
            factory = exotic_photometry._worker_kernel.__globals__["CircularAperture"]
            self.assertIsInstance(factory, ExactApertureMasks)
            factory.original = Mock(side_effect=factory.original)
            pairs = [(r, dr) for r in self.apers for dr in self.annuli]
            index, actual, events = exotic_photometry._measure((0, 65.2, 58.1, pairs, np.geterr()))
            expected = measure_grid(self.original, pixels, {0: (65.2, 58.1)}, self.apers, self.annuli)
            self.assertEqual(index, 0)
            self.assert_bytes(actual, expected)
            self.assertEqual(factory.original.call_count, 20)
            self.assertFalse(exotic_photometry._worker_pixels.flags.writeable)
            self.assertEqual(events, self.messages)

    def test_default_two_process_adapter_matches_original_across_frames(self):
        adapter = ParallelPhotometry(self.original, measure_grid.__code__, self.status,
                                     logging.getLogger(__name__), workers=2)
        self.addCleanup(adapter.close)
        positions = {0: (60.2, 55.1), 1: (90.3, 75.6)}
        for frame in range(2):
            pixels = np.random.default_rng(frame).normal(100, 3, (130, 150))
            pixels[70, 80] = np.nan
            for index, position in positions.items():
                adapter.record(pixels, index, [*position, 1000, 1.5, 1.5, 0, 100])
            actual = measure_grid(adapter, pixels, positions, self.apers, self.annuli)
            expected = measure_grid(self.original, pixels, positions, self.apers, self.annuli)
            self.assert_bytes(actual, expected)
            self.assertIsNotNone(adapter.pool)

    def test_downstream_trial_fits_and_selected_trial_are_identical(self):
        from test_exotic_fitting import native_fit, transit
        times = 2459928.8 + np.linspace(-.07, .07, 40)
        parameters = dict(rprs=.15, aRs=6., pPer=2.15, inc=88., ecc=0., omega=90.,
                          midT=2459928.8, midTUnc=.001, pPerUnc=.000001)
        ld = [.4, .1, .1, 0.]
        model = transit(times, dict(rprs=.15, ars=6., per=2.15, inc=88., ecc=0., omega=90.,
                                   tmid=2459928.8, u0=.4, u1=.1, u2=.1, u3=0.))
        yy, xx = np.mgrid[:100, :130]
        target = np.exp(-((xx - 40.2) ** 2 + (yy - 50.1) ** 2) / 4.5)
        comparison = np.exp(-((xx - 90.3) ** 2 + (yy - 55.6) ** 2) / 4.5)
        rng = np.random.default_rng(61)
        grids = [[], []]
        for value in model:
            pixels = 100 + 1000 * value * target + 1200 * comparison + rng.normal(0, 2, xx.shape)
            for index, kernel in enumerate([self.original, self.cached]):
                grids[index].append(measure_grid(kernel, pixels,
                    {0: (40.2, 50.1), 1: (90.3, 55.6)}, self.apers[[2, 8, 16]], self.annuli[[3, 12]]))
        expected, actual = map(np.asarray, grids)
        self.assert_bytes(actual, expected)
        fit = native_fit()
        airmass = np.linspace(1., 1.4, len(times))
        scores = [[], []]
        state = np.random.get_state()
        try:
            for trial in range(6):
                fits = []
                for index, grid in enumerate([expected, actual]):
                    target_flux, comparison_flux = grid[:, trial * 2, 0], grid[:, trial * 2 + 1, 0]
                    np.random.seed(12)
                    fitted = fit(times, target_flux, comparison_flux, airmass, ld, parameters, times.copy())
                    self.assertIsNotNone(fitted[0])
                    fits.append(fitted)
                    scores[index].append(float(np.std(fitted[0].residuals)))
                for name in ["time", "data", "dataerr", "residuals", "transit"]:
                    self.assert_bytes(getattr(fits[1][0], name), getattr(fits[0][0], name))
                self.assertEqual(fits[1][0].parameters, fits[0][0].parameters)
                self.assertEqual(fits[1][0].errors, fits[0][0].errors)
                for index in [1, 2]:
                    self.assert_bytes(fits[1][index], fits[0][index])
        finally:
            np.random.set_state(state)
        self.assert_bytes(scores[1], scores[0])
        self.assertEqual(int(np.argmin(scores[1])), int(np.argmin(scores[0])))


if __name__ == "__main__":
    unittest.main()
