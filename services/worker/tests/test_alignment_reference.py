from collections import OrderedDict
import unittest
import weakref
import warnings
from unittest.mock import patch

import astroalign
import numpy as np
from scipy.ndimage import shift

from app import alignment_sources as sources
from app.exotic_alignment import accelerated_alignment
from app.alignment_reference import ReferenceAlignment, _plain_positions, _triangle_patterns


class TrianglePatternsTests(unittest.TestCase):
    def test_triangle_positions_order_ties_and_duplicate_removal_match_astroalign(self):
        rng = np.random.default_rng(257)
        fields = [rng.uniform(0., 16000., (n, 2)) for n in range(3, 51)]
        fields.extend(np.indices((n, n)).reshape(2, -1).T.astype("float64") for n in (2, 3, 5, 7))
        fields.extend([
            np.column_stack((np.arange(50.), np.arange(50.))),
            np.array([[1., 2.], [1., np.nextafter(2., 3.)], [2., 2.], [2., 4.]]),
        ])
        for field in fields:
            with self.subTest(shape=field.shape):
                self.assertTrue(_plain_positions(field))
                expected = astroalign._generate_invariants(field)
                actual = _triangle_patterns(field)
                for result, upstream in zip(actual, expected):
                    self.assertEqual(result.shape, upstream.shape)
                    self.assertEqual(result.dtype, upstream.dtype)
                    self.assertEqual(result.tobytes(), upstream.tobytes())

    def test_special_inputs_keep_scalar_warning_and_error_paths(self):
        field = np.arange(12.).reshape(6, 2)
        for unsuitable in (field.astype(np.float32), field[:2], np.vstack([field, field]), -field,
                           field + np.nan, field * 1e8, field * 1e-14, np.ma.array(field)):
            self.assertFalse(_plain_positions(unsuitable))


class ReferenceAlignmentTests(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(101)
        yy, xx = np.indices((200, 200))
        self.image = rng.normal(100, 1, (200, 200))
        for x, y, flux in [(50,50,1000), (120,120,700), (60,130,900), (130,60,500), (85,85,650)]:
            self.image += flux * np.exp(-((xx-x)**2+(yy-y)**2)/4.5)

    @staticmethod
    def signature(operation, seed):
        rng = np.random.default_rng(seed)
        with patch.object(np.random, 'default_rng', return_value=rng), warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            try:
                transform, pairs = operation()
                result = tuple(array.tobytes() for array in (transform.params, *pairs))
            except (ValueError, TypeError, astroalign.MaxIterError) as exc:
                result = (type(exc), str(exc))
        return result, [(type(w.message), str(w.message)) for w in caught], rng.bit_generator.state

    def enable_idle_detections(self):
        self.enterContext(patch.object(sources, "_headroom", return_value=True))
        self.enterContext(patch.object(sources, "_owner", None))
        self.enterContext(patch.object(sources, "_pending", None))
        self.enterContext(patch.object(sources, "_detections", OrderedDict()))

    def test_idle_detections_keep_exact_positions_transforms_warnings_and_rng(self):
        self.enable_idle_detections()
        target = shift(self.image, (.3, .7), order=1)
        reference = ReferenceAlignment(self.image)
        expected = self.signature(lambda: reference.find(target), 491)
        sources.offer_frame("job", target.astype(">f8"))
        self.assertTrue(sources.finish_frame(True))
        self.assertIsNone(sources._pending)
        self.assertEqual(len(sources._detections), 1)
        self.assertEqual(self.signature(lambda: reference.find(target), 491), expected)
        self.assertFalse(sources._detections)

    def test_cache_requires_every_detector_pixel_and_unchanged_settings(self):
        self.enable_idle_detections()
        sources.offer_frame("job", self.image)
        self.assertTrue(sources.finish_frame(True))
        changed = self.image.copy()
        changed[1, 1] += 1
        self.assertEqual(sources._index(self.image), sources._index(changed))
        self.assertIs(sources.prepared_sources(astroalign, changed), changed)
        for guard in (patch.object(astroalign, "__version__", "other"),
                      patch.object(astroalign, "_find_sources"),
                      patch.object(sources, "_signature", side_effect=MemoryError),
                      np.errstate(invalid="raise")):
            with guard:
                self.assertIs(sources.prepared_sources(astroalign, self.image), self.image)
        actual = sources.prepared_sources(astroalign, self.image)
        self.assertFalse(actual.flags.writeable)
        self.assertEqual(actual.tobytes(), astroalign._find_sources(self.image)[:50].tobytes())

    def test_cancelled_busy_and_oversized_frames_release_memory(self):
        self.enable_idle_detections()
        temporary = self.image.copy()
        ref = weakref.ref(temporary)
        sources.offer_frame("job", temporary)
        del temporary
        self.assertIsNotNone(ref())
        with patch.object(astroalign, "_find_sources", side_effect=AssertionError) as detect:
            self.assertFalse(sources.finish_frame(False))
            self.assertIsNone(ref())
            for guard in (patch.object(sources, "_headroom", return_value=False),
                          patch.object(sources, "_headroom", side_effect=MemoryError),
                          patch.object(sources, "_MAX_PIXELS", 1)):
                with guard:
                    sources.offer_frame("job", self.image)
                    self.assertFalse(sources.finish_frame(True))
            detect.assert_not_called()

    def test_alignment_error_releases_all_unused_frames(self):
        self.enable_idle_detections()
        sources.offer_frame("job", self.image)
        self.assertTrue(sources.finish_frame(True))
        sources.offer_frame("job", self.image)
        namespace = {}
        exec("def transformation(*args): pass", namespace)
        namespace["view_as_windows"] = object()
        with self.assertRaisesRegex(RuntimeError, "stopped"):
            with accelerated_alignment(namespace):
                raise RuntimeError("stopped")
        self.assertFalse(sources._detections)
        self.assertIsNone(sources._owner)
        self.assertIsNone(sources._pending)

    def test_warnings_errors_and_expired_jobs_retain_ordinary_detection(self):
        self.enable_idle_detections()
        def warn(*args, **kwargs):
            warnings.warn("no source", RuntimeWarning)
        for side_effect in (MemoryError, ValueError, warn):
            with patch.object(astroalign, "_find_sources", side_effect=side_effect):
                sources.offer_frame("job", self.image)
                self.assertFalse(sources.finish_frame(True))
        with patch.object(sources, "_MAX_FRAMES", 2):
            for offset in range(3):
                sources.offer_frame("job", self.image + offset)
                self.assertTrue(sources.finish_frame(True))
        self.assertEqual(len(sources._detections), 2)
        self.assertIs(sources.prepared_sources(astroalign, self.image), self.image)
        sources.offer_frame("other", self.image)
        self.assertFalse(sources._detections)
        sources.finish_frame(False)

    def test_transforms_matches_random_draws_and_failures_are_exact_with_one_reference_detection(self):
        targets = [shift(self.image, (.3,.7), order=1), shift(self.image, (-1,2), order=1), np.zeros_like(self.image)]
        detect = astroalign._find_sources
        with patch.object(astroalign, '_find_sources', wraps=detect) as detection:
            reference = ReferenceAlignment(self.image)
            self.assertIsNot(reference.source, self.image)
            self.assertEqual(detection.call_count, 1)
            for index, target in enumerate(targets):
                before = detection.call_count
                actual = self.signature(lambda: reference.find(target), 17 + index)
                self.assertEqual(detection.call_count - before, 1, 'Only the target must be redetected')
                expected = self.signature(lambda: astroalign.find_transform(self.image, target), 17 + index)
                self.assertEqual(actual, expected)

    def test_warnings_keep_original_detection_and_warning_policy(self):
        detect = astroalign._find_sources
        def noisy(*args, **kwargs):
            warnings.warn('detection warning fixture', RuntimeWarning)
            return detect(*args, **kwargs)
        with patch.object(astroalign, '_find_sources', side_effect=noisy):
            with warnings.catch_warnings(record=True) as caught:
                reference = ReferenceAlignment(self.image)
            self.assertEqual(caught, [])
            self.assertIs(reference.source, self.image)
            actual = self.signature(lambda: reference.find(self.image), 17)
            expected = self.signature(lambda: astroalign.find_transform(self.image, self.image), 17)
            self.assertEqual(actual, expected)
            self.assertEqual(len(actual[1]), 2)

    def test_unknown_versions_and_failed_extraction_retain_the_image_path(self):
        with patch.object(astroalign, '__version__', 'future'), patch.object(astroalign, '_find_sources') as detect:
            self.assertIs(ReferenceAlignment(self.image).source, self.image)
            detect.assert_not_called()
        with patch.object(astroalign, '_find_sources', side_effect=ValueError('fixture')):
            self.assertIs(ReferenceAlignment(self.image).source, self.image)
        empty = np.zeros_like(self.image)
        reference = ReferenceAlignment(empty)
        self.assertIs(reference.source, empty)
        self.assertEqual(self.signature(lambda: reference.find(self.image), 17),
                         self.signature(lambda: astroalign.find_transform(empty, self.image), 17))

    def test_reference_patterns_are_generated_once_with_exact_tracking_results(self):
        targets = [shift(self.image, (.3,.7), order=1), shift(self.image, (-1,2), order=1), np.zeros_like(self.image)]
        expected = [self.signature(lambda target=target: astroalign.find_transform(self.image, target), 70+i)
                    for i, target in enumerate(targets)]
        generate = astroalign._generate_invariants
        with patch.object(astroalign, '_generate_invariants', wraps=generate) as patterns:
            reference = ReferenceAlignment(self.image)
            for i, target in enumerate(targets):
                actual = self.signature(lambda: reference.find(target), 70+i)
                self.assertEqual(actual, expected[i])
            self.assertEqual(patterns.call_count, 3, 'One reference plus two readable target patterns')
            self.assertIs(astroalign._generate_invariants, patterns, 'Do not patch global Astroalign functions')

    def test_batching_keeps_astroalign_matches_and_falls_back_on_memory_pressure(self):
        target = shift(self.image, (.3,.7), order=1)
        expected = self.signature(lambda: astroalign.find_transform(self.image, target), 17)
        for failure in (None, MemoryError("test")):
            with patch("app.alignment_reference._triangle_patterns", wraps=_triangle_patterns, side_effect=failure) as batch:
                reference = ReferenceAlignment(self.image)
                self.assertEqual(self.signature(lambda: reference.find(target), 17), expected)
                self.assertEqual(batch.call_count, 2)

    def test_changed_pattern_settings_bypass_cached_patterns(self):
        reference = ReferenceAlignment(self.image)
        self.signature(lambda: reference.find(self.image), 17)
        with patch.object(astroalign, 'NUM_NEAREST_NEIGHBORS', 4):
            self.assertEqual(self.signature(lambda: reference.find(self.image), 17),
                             self.signature(lambda: astroalign.find_transform(self.image, self.image), 17))

    def test_changed_target_detection_uses_the_live_library_without_a_stale_snapshot(self):
        reference = ReferenceAlignment(self.image)
        self.signature(lambda: reference.find(self.image), 17)
        with patch.object(astroalign, '_find_sources', side_effect=ValueError('detection fixture')):
            self.assertEqual(self.signature(lambda: reference.find(self.image), 17),
                             self.signature(lambda: astroalign.find_transform(reference.source, self.image), 17))


if __name__ == '__main__':
    unittest.main()
