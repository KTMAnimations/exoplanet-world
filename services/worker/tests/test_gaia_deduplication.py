"""Preserve comparison-star choices while avoiding scalar all-pairs matching."""
import time
import unittest
from threading import Event
from unittest.mock import patch

import astropy.units as u
import numpy as np
from astropy.coordinates import BaseCoordinateFrame, SkyCoord

from app.comparison_stars import append_gaia_candidates


def entry(index, sky, **changes):
    return {"source_id": str(index), "sky": sky, "ra": sky.ra.deg, "dec": sky.dec.deg,
            "ruwe": 1., "phot_g_mean_flux_over_error": 500., "phot_g_mean_mag": 12., **changes}


def scalar_choices(catalog, initial):
    """Original ordered greedy separation rule, for already quality-passing rows."""
    accepted = list(initial)
    identifiers = []
    for row in catalog:
        if any(row["sky"].separation(other["sky"]).arcsec < 5 for other in accepted):
            continue
        accepted.append(row)
        identifiers.append(row["source_id"])
    return identifiers


class GaiaDeduplicationTests(unittest.TestCase):
    def test_vector_matching_preserves_scalar_greedy_order_across_wrap_pole_and_boundary(self):
        for center in (SkyCoord(15., 20., unit=u.deg), SkyCoord(359.999, 0., unit=u.deg),
                       SkyCoord(120., 89.99, unit=u.deg)):
            # Close chains must preserve first-accepted ordering, not collapse
            # transitive clusters. Include both sides of the strict 5" limit.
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

    def test_quality_and_target_magnitude_boundaries_remain_unchanged(self):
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
        self.assertEqual([row["source_id"] for row in candidates], ["ruwe-pass", "flux-pass", "low-edge", "high-edge"])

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
            # Fail early if scalar all-pairs work is accidentally reintroduced.
            self.assertLessEqual(calls[0], len(catalog))
            return original(sky, others, *args, **kwargs)

        candidates = []
        began = time.monotonic()
        with patch.object(BaseCoordinateFrame, "separation", autospec=True, side_effect=bounded_batches):
            append_gaia_candidates(catalog, candidates, 12., Event())
        self.assertLess(time.monotonic() - began, 10.)
        self.assertEqual([row["source_id"] for row in candidates], [str(i) for i in range(2000)])


if __name__ == "__main__":
    unittest.main()
