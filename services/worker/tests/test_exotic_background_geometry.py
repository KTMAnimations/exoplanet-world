"""Keep exact grid values, boundary behavior and a fixed memory bound."""
import unittest
import warnings
import gc
import weakref

import numpy as np

from app.exotic_aperture_cache import cached_aperture_kernel
from app.exotic_background_geometry import verified_geometry
from test_exotic_centroids import image_helpers
from test_exotic_photometry import measure_grid


class BackgroundGeometryTests(unittest.TestCase):
    def setUp(self):
        self.helpers, self.status, self.messages = image_helpers()
        self.mesh = self.helpers['mesh_box']
        self.geometry = verified_geometry(self.mesh)
        self.assertIsNotNone(self.geometry)

    def test_shape_edges_rounding_boundaries_and_subpixel_distances_are_exact(self):
        for shape in [(1, 1), (2, 7), (64, 81), (300, 310), (65536, 2)]:
            height, width = shape
            positions = [(-0., 0.), (.5, .5), (np.nextafter(.5, 0), np.nextafter(.5, 1)),
                         (.1, .2), (.2, .1), (width-1., height-1.), (width-.1, height-.1)]
            for xc, yc in positions:
                for r, dr in [(0., 1e-12), (.1, .2), (.5, .5), (2., 4.),
                              (31.5, .5), (50.5, 12.5), (63., 65.)]:
                    with self.subTest(shape=shape, position=(xc, yc), radii=(r, dr)):
                        actual = self.geometry.get(shape, xc, yc, r, dr)
                        self.assertIsNotNone(actual)
                        xv, yv = self.mesh([xc, yc], np.round(r+dr), maxx=width, maxy=height)
                        expected = (xv, yv, ((xv-xc)**2 + (yv-yc)**2)**.5)
                        for value, reference in zip(actual, expected):
                            self.assertEqual((value.shape, value.dtype, value.tobytes()),
                                             (reference.shape, reference.dtype, reference.tobytes()))
                            self.assertFalse(value.flags.writeable)

    def test_growth_eviction_and_clear_are_bounded(self):
        for index in range(40):
            xc, yc = 400.+index*.001, 400.1
            for r, dr in [(1., 2.), (63., 65.)]:
                self.assertIsNotNone(self.geometry.get((1024, 1024), xc, yc, r, dr))
                self.assertLessEqual(len(self.geometry.cache), 16)
                self.assertLessEqual(self.geometry.bytes, 32*1024**2)
                self.assertEqual(self.geometry.bytes,
                                 sum(a.nbytes for entry in self.geometry.cache.values() for a in entry[1:]))
        self.assertEqual(len(self.geometry.cache), 16)
        self.geometry.clear()
        self.assertEqual((len(self.geometry.cache), self.geometry.bytes), (0, 0))

    def test_unknown_bodies_unsupported_geometry_and_error_policies_are_not_reused(self):
        self.assertIsNone(verified_geometry(None))
        self.assertIsNone(verified_geometry(lambda *args, **kwargs: self.mesh(*args, **kwargs)))
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            for shape, xc, yc, r, dr in [((0, 64), 1., 1., 2., 3.),
                    ((65537, 64), 1., 1., 2., 3.), ((64, 64), -1., 1., 2., 3.),
                    ((64, 64), np.nan, 1., 2., 3.), ((64, 64), np.inf, 1., 2., 3.),
                    ((64, 64), 64., 1., 2., 3.), ((64, 64), 1., 1., 128., 128.),
                    ((64, 64), 1., 1., -1., 3.), ((64, 64), 1., 1., 2., -1.),
                    ((64, 64), np.float32(1), 1., 2., 3.), ((64, 64), 1, 1., 2., 3.)]:
                self.assertIsNone(self.geometry.get(shape, xc, yc, r, dr))
            for errors in [dict(under='warn'), dict(over='raise'), dict(invalid='ignore')]:
                with np.errstate(**errors):
                    self.assertIsNone(self.geometry.get((64, 64), 1., 1., 2., 3.))
        self.assertEqual(caught, [])
        self.assertEqual(self.geometry.bytes, 0)

    def test_aperture_results_warnings_and_failures_match_at_image_edges(self):
        original = self.helpers['aperPhot']
        cached = cached_aperture_kernel(original, caller_code=measure_grid.__code__)
        pixels = np.random.default_rng(36).integers(90, 110, (64, 81)).astype(float)
        before = pixels.tobytes()
        def signature(kernel, position, radius, annulus):
            self.messages.clear()
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always')
                try:
                    values = measure_grid(kernel, pixels, {0: position}, np.asarray([radius]), np.asarray([annulus]))
                    result = (values.dtype, values.shape, values.tobytes())
                except Exception as error:
                    result = (type(error), str(error))
            return result, self.messages.copy(), [(type(w.message), str(w.message)) for w in caught]
        for position in [(-1., -1.), (-0., 0.), (.5, .5), (40.2, 31.9), (80.9, 63.9), (81., 64.), (np.nan, 1.)]:
            for radius, annulus in [(-2., 3.), (0., 3.), (2., 4.), (4., 1e-12), (130., 10.)]:
                with self.subTest(position=position, radius=radius, annulus=annulus):
                    self.assertEqual(signature(cached, position, radius, annulus),
                                     signature(original, position, radius, annulus))
        self.assertGreater(cached.__globals__['skybg_phot'].early_hits, 0)
        self.assertEqual(pixels.tobytes(), before)

    def test_unrecognized_mesh_retains_the_previous_kernel_and_direct_calls_cannot_reuse_state(self):
        original = self.helpers['aperPhot']
        self.helpers['mesh_box'] = lambda *args, **kwargs: self.mesh(*args, **kwargs)
        cached = cached_aperture_kernel(original, caller_code=measure_grid.__code__)
        background = cached.__globals__['skybg_phot']
        self.assertIsNone(background.geometry)
        pixels = np.random.default_rng(42).integers(90, 110, (64, 64)).astype(float)
        args = (pixels, {0: (32.2, 31.7)}, np.array([2., 4.]), np.array([4., 8.]))
        self.assertEqual(measure_grid(cached, *args).tobytes(), measure_grid(original, *args).tobytes())
        self.assertEqual(background.early_hits, 0)
        self.assertIsNone(background.retained_mode(pixels, 0, 32.2, 31.7, 4., 4.))

    def test_frame_changes_clear_geometry_without_retaining_detector_arrays(self):
        original = self.helpers['aperPhot']
        cached = cached_aperture_kernel(original, caller_code=measure_grid.__code__)
        background = cached.__globals__['skybg_phot']
        pixels = np.random.default_rng(48).integers(90, 110, (64, 64)).astype(float)
        reference = weakref.ref(pixels)
        measure_grid(cached, pixels, {0: (32.2, 31.7)}, np.array([2.]), np.array([4.]))
        self.assertGreater(background.early_hits, 0)
        previous_keys = set(background.geometry.cache)
        del pixels
        gc.collect()
        self.assertIsNone(reference())
        replacement = np.full((64, 64), 17.)
        arguments = (replacement, {0: (20.2, 19.9)}, np.array([2.]), np.array([4.]))
        self.assertEqual(measure_grid(cached, *arguments).tobytes(), measure_grid(original, *arguments).tobytes())
        self.assertFalse(previous_keys.intersection(background.geometry.cache))
