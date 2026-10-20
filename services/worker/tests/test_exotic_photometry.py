import logging
import unittest
from unittest.mock import Mock

import numpy as np

from app.exotic_photometry import ParallelPhotometry, parallel_photometry
from test_exotic_centroids import image_helpers


def measure_grid(kernel, image, positions, apers, annuli):
    values = []
    for r in apers:
        for dr in annuli:
            for index, position in positions.items():
                values.append(kernel(image, index, *position, r, dr))
    return np.asarray(values)


class ParallelPhotometryTests(unittest.TestCase):
    def setUp(self):
        self.helpers, self.status, _ = image_helpers()
        self.original = self.helpers["aperPhot"]
        self.adapter = ParallelPhotometry(self.original, measure_grid.__code__, self.status,
                                         logging.getLogger(__name__), workers=2)
        self.addCleanup(self.adapter.close)
        self.positions = {0: (80.2, 78.1), 1: (110.3, 82.5)}
        self.sigma = 1.5
        self.apers, self.annuli = np.linspace(1.5, 6, 20), np.linspace(6, 15, 19)
        self.apers *= self.sigma
        self.annuli *= self.sigma
        self.image = np.random.default_rng(10).normal(100, 5, (165, 175))

    def record(self, image):
        for index, position in self.positions.items():
            self.adapter.record(image, index, [*position, 500, self.sigma, self.sigma, 0, 100])

    def test_shared_pixel_processes_match_entire_original_grid_and_refresh_each_frame(self):
        first = self.image.copy()
        first[100, 100] = np.nan
        first[82, 110] = np.nan
        first[2, 3] = np.inf
        images = [first, self.image + 17]
        for index, image in enumerate(images):
            before = image.tobytes()
            self.record(image)
            actual = measure_grid(self.adapter, image, self.positions, self.apers, self.annuli)
            expected = measure_grid(self.original, image, self.positions, self.apers, self.annuli)
            with self.subTest(frame=index):
                self.assertEqual(actual.dtype, expected.dtype)
                self.assertEqual(actual.tobytes(), expected.tobytes())
                self.assertEqual(image.tobytes(), before)
                self.assertIsNotNone(self.adapter.pool)
                self.assertEqual(self.adapter.shared.nbytes, image.nbytes)
                self.assertEqual(len(self.adapter.results), len(self.positions) * 380)
        self.adapter.close()
        self.assertIsNone(self.adapter.pool)
        self.assertIsNone(self.adapter.shared)

    def test_other_callers_untracked_positions_and_other_dtypes_keep_original(self):
        self.record(self.image)
        for image, index, pos in [(self.image, 0, self.positions[0]),
                                  (self.image, 1, (5, 7)), (self.image.astype(np.float32), 0, self.positions[0])]:
            actual = self.adapter(image, index, *pos, 2.5, 4)
            expected = self.original(image, index, *pos, 2.5, 4)
            np.testing.assert_array_equal(actual, expected)
        self.assertIsNone(self.adapter.pool)

    def test_extra_requested_apertures_use_original_value(self):
        self.record(self.image)
        # Extra radii cannot accidentally receive a neighboring cached trial.
        apers, annuli = np.array([7.123]), np.array([9.234])
        actual = measure_grid(self.adapter, self.image, self.positions, apers, annuli)
        expected = measure_grid(self.original, self.image, self.positions, apers, annuli)
        self.assertEqual(actual.tobytes(), expected.tobytes())

    def test_numpy_error_handling_is_preserved_in_child_trials(self):
        image = self.image.copy()
        image[76, 78] = np.inf  # A zero-weight corner gives the original 0*inf.
        self.record(image)
        with np.errstate(invalid="raise"):
            with self.assertRaises(FloatingPointError):
                self.original(image, 0, *self.positions[0], self.apers[0], self.annuli[0])
            with self.assertRaises(FloatingPointError):
                measure_grid(self.adapter, image, self.positions, self.apers[:1], self.annuli[:1])

    def test_single_core_and_missing_centroids_do_not_start_children(self):
        single = ParallelPhotometry(self.original, measure_grid.__code__, self.status,
                                    logging.getLogger(__name__), workers=1)
        self.addCleanup(single.close)
        for adapter in [single, self.adapter]:
            actual = measure_grid(adapter, self.image, self.positions, self.apers[:1], self.annuli[:1])
            expected = measure_grid(self.original, self.image, self.positions, self.apers[:1], self.annuli[:1])
            self.assertEqual(actual.tobytes(), expected.tobytes())
            self.assertIsNone(adapter.pool)

    def test_tracking_and_context_cleanup_restore_original_functions(self):
        namespace = {**self.helpers, "log": logging.getLogger(__name__)}
        original_fit, original_aperture = namespace["fit_centroid"], namespace["aperPhot"]
        def entry():
            pass
        namespace["plateStatus"] = self.status
        with self.assertRaisesRegex(RuntimeError, "cleanup"):
            with parallel_photometry(namespace, entry):
                self.assertIsInstance(namespace["aperPhot"], ParallelPhotometry)
                self.assertIsNot(namespace["fit_centroid"], original_fit)
                raise RuntimeError("cleanup")
        self.assertIs(namespace["fit_centroid"], original_fit)
        self.assertIs(namespace["aperPhot"], original_aperture)

    def test_centroid_tracking_keeps_guard_results_exact(self):
        expected = np.array([80.2, 78.1, 500, 1.5, 1.5, 0, 100])
        original = Mock(return_value=expected)
        tracked = self.adapter.track_centroid(original)
        actual = tracked(self.image, (80, 78), 0, box=5)
        self.assertIs(actual, expected)
        original.assert_called_once_with(self.image, (80, 78), 0, box=5)
        self.assertEqual(self.adapter.positions[0], tuple(expected[:2]))
