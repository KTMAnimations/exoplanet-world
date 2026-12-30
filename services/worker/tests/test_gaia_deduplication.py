"""keeps comparison choices without all pairs"""
import time
import unittest
from threading import Event
from unittest.mock import patch

import astropy.units as u
import numpy as np
from astropy.coordinates import BaseCoordinateFrame, SkyCoord

from app.comparison_stars import _nearby, append_gaia_candidates


def entry(index, sky, **changes):
    return {"source_id": str(index), "sky": sky, "ra": sky.ra.deg, "dec": sky.dec.deg,
            "ruwe": 1., "phot_g_mean_flux_over_error": 500., "phot_g_mean_mag": 12., **changes}


def scalar_choices(catalog, initial):
    """original greedy separation rule"""
    accepted = list(initial)
    identifiers = []
    for row in catalog:
        if any(row["sky"].separation(other["sky"]).arcsec < 5 for other in accepted):
            continue
        accepted.append(row)
        identifiers.append(row["source_id"])
    return identifiers


class GaiaDeduplicationTests(unittest.TestCase):
    def test_variable_and_neighbor_flags_match_scalar_angular_cutoffs(self):
        offsets = np.array([0, .499999, .5, .500001, 4.999999, 5, 5.000001, 14.999999, 15, 15.000001])
        for center in (SkyCoord(359.999, 0., unit=u.deg), SkyCoord(120., 89.99, unit=u.deg)):
            points = center.directional_offset_by(90 * u.deg, offsets * u.arcsec)
            positions = SkyCoord([*points, SkyCoord(float("nan"), 0., unit=u.deg)])
            reference = SkyCoord([center, SkyCoord(10., float("nan"), unit=u.deg)])
            distances = np.array([point.separation(center).arcsec for point in positions])
            np.testing.assert_array_equal(_nearby(positions, reference, 5, Event()), distances < 5)
            np.testing.assert_array_equal(_nearby(positions, reference, 15, Event(), minimum=.5),
                                          (distances > .5) & (distances < 15))

    def test_close_chains_keep_order_across_batches(self):
        catalog = [entry(index, SkyCoord(index * .01, 0., unit=u.deg)) for index in range(256)]
        last = catalog[-1]["sky"]
        for offset in (4., 8., 12., 16.):
            catalog.append(entry(len(catalog), last.directional_offset_by(90 * u.deg, offset * u.arcsec)))
        catalog.extend(entry(index, SkyCoord(index * .01, 0., unit=u.deg)) for index in range(260, 512))
        candidates = []
        append_gaia_candidates(catalog, candidates, None, Event())
        self.assertEqual([row["source_id"] for row in candidates], [str(i) for i in range(512) if i not in (256, 258)])

    def test_vector_matching_preserves_scalar_greedy_order_across_wrap_pole_and_boundary(self):
        for center in (SkyCoord(15., 20., unit=u.deg), SkyCoord(359.999, 0., unit=u.deg),
                       SkyCoord(120., 89.99, unit=u.deg)):
            #close chains keep first accepted order
            offsets = [0., 4., 8., 13., 18.000001, 22.999999, 28.000001]
            catalog = [entry(i, center.directional_offset_by(90 * u.deg, offset * u.arcsec))
                       for i, offset in enumerate(offsets)]
            rng = np.random.default_rng(19)
            for i in range(32):
                sky = center.directional_offset_by(rng.uniform(0, 360) * u.deg, rng.uniform(30, 300) * u.arcsec)
                catalog.append(entry(i + len(offsets), sky))
            initial = [{"sky": center.directional_offset_by(0 * u.deg, 20 * u.arcsec),
                        "source": "AAVSO", "label": "existing"}]
            expected = scalar_choices(catalog, initial)
            actual = list(initial)
            append_gaia_candidates(catalog, actual, 12., Event())
            self.assertIs(actual[0], initial[0])
            self.assertEqual([row["source_id"] for row in actual[1:]], expected)
            self.assertTrue(all(row["source"] == "Gaia" and row["magnitude_band"] == "Gaia G" for row in actual[1:]))

    def test_quality_and_brightness_flags_do_not_discard_catalog_candidates(self):
        changes = [
            ("ruwe-reject", {"ruwe": 1.4}), ("ruwe-pass", {"ruwe": 1.399}),
            ("flux-reject", {"phot_g_mean_flux_over_error": 200.}),
            ("flux-pass", {"phot_g_mean_flux_over_error": 200.001}),
            ("low-edge", {"phot_g_mean_mag": 10.}), ("high-edge", {"phot_g_mean_mag": 15.}),
            ("too-bright", {"phot_g_mean_mag": 9.999}), ("too-faint", {"phot_g_mean_mag": 15.001}),
            ("missing-magnitude", {"phot_g_mean_mag": None}),
        ]
        catalog = [entry(name, SkyCoord(15. + index * .01, 20., unit=u.deg), **values)
                   for index, (name, values) in enumerate(changes)]
        candidates = []
        append_gaia_candidates(catalog, candidates, 12., Event())
        self.assertEqual([row["source_id"] for row in candidates], [name for name, _ in changes])

    def test_cancellation_is_checked_during_catalog_deduplication(self):
        event = Event()
        initial = [{"sky": SkyCoord(15., 20., unit=u.deg)}]
        catalog = [entry(i, SkyCoord(15. + (i + 1) * .01, 20., unit=u.deg)) for i in range(3)]
        original = BaseCoordinateFrame.separation

        def cancel_after_first_batch(sky, others, *args, **kwargs):
            event.set()
            return original(sky, others, *args, **kwargs)

        with patch.object(BaseCoordinateFrame, "separation", autospec=True, side_effect=cancel_after_first_batch):
            with self.assertRaises(InterruptedError):
                append_gaia_candidates(catalog, initial, 12., event)

    def test_full_2000_source_query_uses_batched_calls_and_finishes_promptly(self):
        catalog = [entry(index, SkyCoord(15. + index % 50 * .01, 20. + index // 50 * .01, unit=u.deg))
                   for index in range(2000)]
        original = BaseCoordinateFrame.separation
        calls = [0]

        def bounded_batches(sky, others, *args, **kwargs):
            calls[0] += 1
            #fail early on all pairs work
            self.assertLessEqual(calls[0], 64)
            return original(sky, others, *args, **kwargs)

        candidates = []
        began = time.monotonic()
        with patch.object(BaseCoordinateFrame, "separation", autospec=True, side_effect=bounded_batches):
            append_gaia_candidates(catalog, candidates, 12., Event())
        self.assertLess(time.monotonic() - began, 10.)
        self.assertEqual([row["source_id"] for row in candidates], [str(i) for i in range(2000)])


if __name__ == "__main__":
    unittest.main()
