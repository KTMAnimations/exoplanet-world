import unittest
import warnings
from unittest.mock import patch

import astroalign
import numpy as np
from scipy.ndimage import shift

from app.alignment_reference import ReferenceAlignment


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
