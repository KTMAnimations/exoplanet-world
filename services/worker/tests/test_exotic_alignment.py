import ast
import importlib.util
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import warnings

import numpy as np
from skimage.util import view_as_windows

from app.exotic_alignment import (
    AlignmentMedian, _compiled_median, accelerated_alignment, registration_pair, registration_reference,
)


class RegistrationTests(unittest.TestCase):
    def test_pair_has_the_native_stack_pixels_and_reuses_read_only_reference(self):
        rng = np.random.default_rng(310)
        for dtype in (">f4", "<f4", ">f8", "<f8"):
            original = rng.normal(size=(120, 130)).astype(dtype)
            original[0, :5] = (-0., +0., np.nan, np.inf, -np.inf)
            current = np.roll(original, 2, axis=1)
            expected = np.array([current, np.copy(original)])
            reference = registration_reference(original)
            original.fill(1)
            pair = registration_pair([current, reference])
            self.assertEqual(pair.shape, expected.shape)
            self.assertFalse(reference.flags.writeable)
            self.assertIs(pair[1], reference)
            if current.dtype.isnative:
                self.assertTrue(np.shares_memory(pair[0], current))
            for i in range(2):
                self.assertEqual(pair[i].dtype, expected.dtype)
                self.assertEqual(pair[i].tobytes(), expected[i].tobytes())

    def test_mixed_types_and_unprotected_references_keep_full_numpy_stack(self):
        image = np.arange(90.).reshape(10, 9)
        reference = registration_reference(image)
        for current, saved in ((image, image.copy()), (image[::-1], reference), (image.astype(">f4"), reference),
                               (image.astype(np.int16), reference), (np.ma.array(image), reference)):
            actual = registration_pair([current, saved])
            expected = np.array([current, saved])
            self.assertIs(type(actual), np.ndarray)
            self.assertEqual(actual.dtype, expected.dtype)
            self.assertEqual(actual.tobytes(), expected.tobytes())
        with self.assertRaises(ValueError):
            registration_pair([image[:1], reference])

    def test_transform_matches_and_random_draws_stay_identical_for_each_star_field(self):
        import astroalign
        source = Path(importlib.util.find_spec("exotic.exotic").origin)
        body = [node for node in ast.parse(source.read_text()).body
                if isinstance(node, ast.FunctionDef) and node.name == "transformation"]
        namespace = {"np": np, "view_as_windows": view_as_windows, "aa": astroalign}
        exec(compile(ast.Module(body=body, type_ignores=[]), str(source), "exec"), namespace)
        rng = np.random.default_rng(301)
        y, x = np.indices((230, 240))
        first = rng.normal(200., 1., x.shape)
        for cx, cy in rng.uniform(12, 218, (70, 2)):
            first += rng.uniform(400., 800.) * np.exp(-((x - cx)**2 + (y - cy)**2) / 4.)

        def signature(operation):
            random = np.random.default_rng(90)
            with patch.object(np.random, "default_rng", return_value=random):
                result = operation()
                if isinstance(result, tuple):
                    transform, matches = result
                    return transform.params.tobytes(), random.bit_generator.state, [v.tobytes() for v in matches]
                return result.params.tobytes(), random.bit_generator.state

        with accelerated_alignment(namespace, workers=1):
            transform = namespace["transformation"]
            adapter = transform.__globals__["aa"]
            self.assertIs(namespace["aa"], astroalign)
            self.assertIsNot(adapter, astroalign)
            for image in (first, np.roll(first, 7, axis=0).astype(">f8")):
                reference = registration_reference(image)
                for shift in (1, -2):
                    current = np.roll(image, shift, axis=1)
                    before = current.tobytes()
                    stack = np.array([current, image])
                    expected = signature(lambda: astroalign.find_transform(stack[1], stack[0]))
                    pair = registration_pair([current, reference])
                    with patch.object(astroalign, "_find_sources", wraps=astroalign._find_sources) as detect:
                        self.assertEqual(signature(lambda: transform(pair, "science.fits")), expected[:2])
                        self.assertEqual(detect.call_count, 2 if shift == 1 else 1)
                        self.assertEqual(signature(lambda: adapter.find_transform(pair[1][:, :], pair[0])), expected)
                        self.assertEqual(detect.call_count, 3 if shift == 1 else 2)
                    self.assertEqual(current.tobytes(), before)
                with patch.object(astroalign, "_find_sources", wraps=astroalign._find_sources) as detect:
                    adapter.find_transform(reference[1:, 1:], current[1:, 1:])
                    self.assertEqual(detect.call_count, 2)

    def test_raw_and_smoothed_reference_detections_both_survive_fallback(self):
        import astroalign
        namespace = {"np": np, "view_as_windows": view_as_windows, "aa": astroalign}
        exec("def transformation(image, name): return None", namespace)
        rng = np.random.default_rng(173)
        y, x = np.indices((270, 280))
        first = rng.normal(200., 1., x.shape)
        for cx, cy in rng.uniform(15, 251, (32, 2)):
            first += rng.uniform(400., 800.) * np.exp(-((x - cx)**2 + (y - cy)**2) / 6.)
        reference = registration_reference(first)

        def signature(operation, source, target):
            random = np.random.default_rng(505)
            with patch.object(np.random, "default_rng", return_value=random):
                transform, matches = operation(source[:, :], target)
                return transform.params.tobytes(), random.bit_generator.state, [v.tobytes() for v in matches]

        with accelerated_alignment(namespace, workers=1):
            scope = namespace["transformation"].__globals__
            adapter, windows = scope["aa"], scope["view_as_windows"]

            def smooth(image):
                return np.median(windows(image, (5, 5)), axis=(2, 3))

            filtered = smooth(reference)
            self.assertFalse(filtered.flags.writeable)
            with self.assertRaises(ValueError):
                filtered.flags.writeable = True
            for shift in (2, -1):
                current = np.roll(first, shift, axis=1)
                image, target = smooth(current), smooth(reference)
                self.assertTrue(image.flags.writeable)
                self.assertIs(target.base, filtered.base)
                expected = [signature(astroalign.find_transform, reference, current),
                            signature(astroalign.find_transform, filtered, image)]
                with patch.object(astroalign, "_find_sources", wraps=astroalign._find_sources) as detect:
                    actual = [signature(adapter.find_transform, reference, current),
                              signature(adapter.find_transform, target, image)]
                    self.assertEqual(actual, expected)
                    self.assertEqual(detect.call_count, 4 if shift == 2 else 2)
            self.assertEqual(len(adapter.references), 2)


class AlignmentMedianTests(unittest.TestCase):
    def test_serial_runtime_keeps_bounded_alignment_without_a_thread_pool(self):
        support = Path(__file__).resolve().parents[2] / 'browser_runner/browser_support.py'
        code = f'''
import ast, importlib.util, runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import numpy as np
from skimage.util import view_as_windows
from app import exotic_process
source = Path(importlib.util.find_spec('exotic.exotic').origin)
body = [node for node in ast.parse(source.read_text()).body
        if isinstance(node, ast.FunctionDef) and node.name == 'transformation']
aa = SimpleNamespace(find_transform=Mock(side_effect=[ValueError('Use fallback'), ('transform', [])]))
namespace = {{'np': np, 'view_as_windows': view_as_windows, 'aa': aa}}
exec(compile(ast.Module(body=body, type_ignores=[]), str(source), 'exec'), namespace)
runpy.run_path({str(support)!r})['install_serial_runtime']()
images = np.random.default_rng(42).normal(size=(2, 270, 285))
with patch('app.exotic_alignment.ThreadPoolExecutor', side_effect=AssertionError('WASM must stay serial')):
    with exotic_process.accelerated_alignment(namespace):
        adapter = namespace['transformation'].__globals__['view_as_windows']
        assert adapter.workers == 1 and adapter.pool is None
        assert namespace['transformation'](images, 'fixture.fits') == 'transform'
        assert len(adapter.cache) == 2
        expected = [np.median(view_as_windows(image, (5, 5)), axis=(2, 3)) for image in images]
        actual = aa.find_transform.call_args.args
        assert actual[0].tobytes() == expected[1].tobytes()
        assert actual[1].tobytes() == expected[0].tobytes()
'''
        subprocess.run([sys.executable, '-c', code], check=True, capture_output=True, text=True, timeout=60)

    def setUp(self):
        self.adapter = AlignmentMedian(view_as_windows, chunk_bytes=200000)
        self.addCleanup(self.adapter.close)
        self.image = np.random.default_rng(12).normal(size=(270, 285))

    def median(self, image):
        return np.median(self.adapter(image, (5, 5), step=1), axis=(2, 3))

    def test_chunked_parallel_medians_match_numpy_bit_for_bit(self):
        for dtype in (np.float64, np.float32, np.int32, np.uint16):
            with self.subTest(dtype=dtype):
                image = (self.image * 10).astype(dtype)
                before = image.copy()
                actual = self.median(image)
                expected = np.median(view_as_windows(image, (5, 5)), axis=(2, 3))
                self.assertEqual(actual.dtype, expected.dtype)
                self.assertEqual(actual.tobytes(), expected.tobytes())
                np.testing.assert_array_equal(image, before)

    def test_masks_nonfinite_values_and_signed_zero_preserve_original_results(self):
        image = self.image.copy()
        image[2, 3] = np.nan
        image[120, 130] = np.inf
        image[125, 132] = -np.inf
        image[30:40, 45:55] = -0.0
        image[35:45, 50:60] = 0.0
        before = image.tobytes()
        expected = np.median(view_as_windows(image, (5, 5)), axis=(2, 3))
        self.assertEqual(self.median(image).tobytes(), expected.tobytes())
        self.assertEqual(image.tobytes(), before)

    def test_compiled_median_preserves_masked_windows_zero_bits_and_error_policy(self):
        rng = np.random.default_rng(47)
        values = np.array([-0., 0., 1., -1., np.nan, np.nextafter(0., 1.), 1e300, -1e300])
        image = rng.choice(values, size=(270, 285))
        before = image.tobytes()
        expected = np.median(view_as_windows(image, (5, 5)), axis=(2, 3))
        with np.errstate(all="raise"), warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            actual = _compiled_median(image)
        self.assertIsNotNone(actual)
        self.assertEqual(actual.tobytes(), expected.tobytes())
        self.assertFalse(caught)
        self.assertEqual(image.tobytes(), before)
        with patch("app.exotic_alignment._compiled_median", wraps=_compiled_median) as optimized:
            self.assertEqual(self.median(image).tobytes(), expected.tobytes())
            optimized.assert_called_once()

    def test_special_payloads_and_representations_keep_numpy(self):
        for bits in (0x7ff0000000000000, 0xfff0000000000000,
                     0x7ff8000000000012, 0xfff8000000000000, 0x7ff0000000000001):
            image = self.image.copy()
            image.view(np.uint64)[100, 100] = bits
            before = image.tobytes()
            self.assertIsNone(_compiled_median(image))
            with np.errstate(all="ignore"):
                expected = np.median(view_as_windows(image, (5, 5)), axis=(2, 3))
                actual = self.median(image)
            self.assertEqual(actual.tobytes(), expected.tobytes())
            self.assertEqual(image.tobytes(), before)
        for image in (self.image.astype(np.float32), self.image.astype(">f8"),
                      self.image.astype(np.int16), self.image.view(np.ma.MaskedArray)):
            self.assertIsNone(_compiled_median(image))

    def test_compiled_memory_failure_falls_back_to_bounded_numpy(self):
        expected = np.median(view_as_windows(self.image, (5, 5)), axis=(2, 3))
        with patch("scipy.signal.medfilt2d", side_effect=MemoryError("optional allocation")):
            self.assertEqual(self.median(self.image).tobytes(), expected.tobytes())

    def test_optional_host_preserves_nan_windows_input_bytes_and_independent_results(self):
        image = self.image[:, ::-1].copy()
        image[12, 17] = np.nan
        image[100:110, 120:130] = -0.
        before = image.tobytes()
        expected = np.median(view_as_windows(image, (5, 5)), axis=(2, 3))
        def host(source, height, width):
            self.assertTrue(source.flags.c_contiguous)
            self.assertTrue(np.isfinite(source).all())
            self.assertEqual(source.shape, (height, width))
            return np.median(view_as_windows(source, (5, 5)), axis=(2, 3)).tobytes()
        with patch('app.exotic_alignment.host_median', side_effect=host) as callback, \
                patch('scipy.signal.medfilt2d', side_effect=AssertionError('host should handle this image')):
            with np.errstate(all='raise'):
                actual = self.median(image)
            callback.assert_called_once()
            self.assertEqual(actual.tobytes(), expected.tobytes())
            actual[:] = 7
            self.assertEqual(self.median(image.copy()).tobytes(), expected.tobytes())
        self.assertEqual(image.tobytes(), before)

    def test_optional_host_failure_and_bad_shape_keep_scipy(self):
        expected = np.median(view_as_windows(self.image, (5, 5)), axis=(2, 3))
        for callback in (lambda *_: None, lambda *_: b'bad', Mock(side_effect=MemoryError('optional host'))):
            with patch('app.exotic_alignment.host_median', callback):
                self.assertEqual(_compiled_median(self.image).tobytes(), expected.tobytes())

    def test_special_pixels_never_reach_host_and_cleanup_is_optional(self):
        callback = Mock(side_effect=AssertionError('unsafe host input'))
        for bits in (0x7ff0000000000000, 0xfff0000000000000, 0x7ff0000000000001, 0x7ff8000000000012):
            image = self.image.copy()
            image.view(np.uint64)[0, 0] = bits
            with patch('app.exotic_alignment.host_median', callback):
                self.assertIsNone(_compiled_median(image))
        callback.assert_not_called()
        with patch('app.exotic_alignment.host_median', callback):
            self.adapter.close()
        callback.release.assert_called_once()

    def test_reference_copies_hit_cache_and_changed_pixels_invalidate_it(self):
        original = self.median(self.image)
        self.assertEqual(len(self.adapter.cache), 1)
        result = self.median(self.image.copy())
        result[:] = -100  #downstream changes cannot poison cache
        self.assertEqual(self.median(self.image).tobytes(), original.tobytes())
        self.assertEqual(len(self.adapter.cache), 1)
        changed = self.image.copy()
        changed[100:110, 100:110] = 500
        expected = np.median(view_as_windows(changed, (5, 5)), axis=(2, 3))
        self.assertEqual(self.median(changed).tobytes(), expected.tobytes())
        self.assertEqual(len(self.adapter.cache), 2)

    def test_cache_is_bounded_and_supports_strided_images(self):
        self.adapter.close()
        self.adapter = AlignmentMedian(view_as_windows, workers=1, cache_bytes=700000)
        for offset in range(4):
            image = (self.image + offset)[:, ::-1]
            expected = np.median(view_as_windows(image, (5, 5)), axis=(2, 3))
            self.assertEqual(self.median(image).tobytes(), expected.tobytes())
            self.assertLessEqual(self.adapter.cached_bytes, 700000)
            self.assertLessEqual(len(self.adapter.cache), 2)
        self.adapter.close()
        self.assertEqual(self.adapter.cached_bytes, 0)
        self.assertEqual(len(self.adapter.cache), 0)

    def test_adapted_medians_never_request_the_full_window_view(self):
        #32-bit runtime cannot hold full frame
        def bounded(image, shape, step=1):
            view = view_as_windows(image, shape, step=step)
            if view.nbytes > 300000:
                raise ValueError("array is too big")
            return view
        self.adapter.close()
        self.adapter = AlignmentMedian(bounded, chunk_bytes=200000)
        for dtype in (np.float64, np.float32, np.uint16):
            with self.subTest(dtype=dtype):
                image = (self.image * 10).astype(dtype)
                expected = np.median(view_as_windows(image, (5, 5)), axis=(2, 3))
                self.assertEqual(self.median(image).tobytes(), expected.tobytes())
        with self.assertRaisesRegex(ValueError, "too big"):
            np.median(self.adapter(self.image, (5, 5)), axis=(2, 3), keepdims=True)

    def test_small_and_other_window_calls_keep_native_behavior(self):
        for image, shape, step in [(self.image[:20], (5, 5), 1),
                                   (self.image, 5, 1), (self.image, (3, 3), 1),
                                   (self.image, (5, 5), 2)]:
            actual = self.adapter(image, shape, step=step)
            expected = view_as_windows(image, shape, step=step)
            self.assertIsInstance(actual, np.ndarray)
            np.testing.assert_array_equal(actual, expected)

    def test_other_median_options_delegate_without_changing_dispatch(self):
        window = self.adapter(self.image, (5, 5))
        expected = np.median(view_as_windows(self.image, (5, 5)), axis=(2, 3), keepdims=True)
        actual = np.median(window, axis=(2, 3), keepdims=True)
        np.testing.assert_array_equal(actual, expected)
        self.assertEqual(len(self.adapter.cache), 0)

    def test_only_pinned_transform_uses_adapter_and_restores_it_after_failure(self):
        source = Path(importlib.util.find_spec("exotic.exotic").origin)
        body = [node for node in ast.parse(source.read_text()).body
                if isinstance(node, ast.FunctionDef) and node.name == "transformation"]
        aa = SimpleNamespace(find_transform=Mock(side_effect=[ValueError("Use fallback"), ("transform", [])]))
        namespace = {"np": np, "view_as_windows": view_as_windows, "aa": aa}
        exec(compile(ast.Module(body=body, type_ignores=[]), str(source), "exec"), namespace)
        original = namespace["transformation"]
        images = np.stack([self.image, self.image + 1])
        with self.assertRaisesRegex(RuntimeError, "cleanup"):
            with accelerated_alignment(namespace):
                patched = namespace["transformation"]
                self.assertIsNot(patched, original)
                self.assertIs(namespace["view_as_windows"], view_as_windows)
                self.assertEqual(patched(images, "fixture.fits"), "transform")
                expected = [np.median(view_as_windows(image, (5, 5)), axis=(2, 3)) for image in images]
                args = aa.find_transform.call_args.args
                self.assertEqual(args[0].tobytes(), expected[1].tobytes())
                self.assertEqual(args[1].tobytes(), expected[0].tobytes())
                raise RuntimeError("cleanup")
        self.assertIs(namespace["transformation"], original)
