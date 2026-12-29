"""End-to-end field-vetting checks on real worker records with seeded injections."""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.roman.field_vetting import vet_field
from app.roman.files import (
    load_curve,
    result_id,
    revision_dir,
    save,
    save_curve,
    source_key,
    source_path,
)
from app.roman.models import LightCurve, Source


EPOCH = 2461420.0
DURATION = 0.1


def _signal(
    kind="single_dip", epoch=EPOCH, period=None, band="F146", duration=DURATION
):
    events = [
        {"epoch": epoch + k * (period or 0), "points": 8, "snr": 12.0}
        for k in range(1 if not period else int(4 / period) + 1)
    ]
    return {
        "kind": kind,
        "band": band,
        "epoch": epoch,
        "duration_hours": 24 * duration,
        "period_days": period,
        "events": events,
    }


def _curve(
    i,
    *,
    dip=0,
    period=None,
    epoch=EPOCH,
    ra_offset=None,
    coords=True,
    identified=True,
    seconds_offset=0,
    detector=6,
    band="F146",
    system="BJD_TDB",
):
    time = EPOCH + np.arange(-35, 436) / 100.0
    ref = epoch
    offsets = time - ref
    if period:
        offsets -= np.rint(offsets / period) * period
    error = 0.0015
    rng = np.random.default_rng([10, i])
    noise = rng.normal(0, 0.5, len(time))
    flux = 1.0 + error * (noise + (time - EPOCH) * 0.1 - dip * (abs(offsets) < 0.051))
    offset = i * 5.0 if ra_offset is None else ra_offset
    source = (
        Source(f"star-{i}", (359.99995 + offset / 3600) % 360, 0.0)
        if coords
        else Source(f"star-{i}")
    )
    return LightCurve(
        source,
        time + seconds_offset / 86400,
        flux,
        np.full(len(time), error),
        np.full(len(time), band),
        np.full(len(time), 66.0),
        np.zeros(len(time)),
        system,
        exposure_id=np.array([f"visit-{j}" for j in range(len(time))])
        if identified
        else None,
        extras={"detector": np.full(len(time), detector)},
    )


class FieldTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.rev = revision_dir(Path(directory.name), 1)
        self.rows = []

    def add(self, curve, *signals):
        base = source_path(self.rev, source_key(curve.source_id))
        save_curve(base.with_suffix(".npz"), curve)
        records = []
        for i, sig in enumerate(signals or (None,)):
            row = {
                "id": result_id(1, curve.source_id, i),
                "source_id": curve.source_id,
                "ra_deg": curve.source.ra_deg,
                "dec_deg": curve.source.dec_deg,
                "time_system": curve.time_system,
                "usable": int(curve.valid.sum()),
                "kind": sig["kind"] if sig else "no_signal",
            }
            records.append({"summary": row, "signal": sig})
            self.rows.append(row)
        save(base.with_suffix(".json"), {"results": records})
        return records[0]["summary"]["id"]

    def test_shared_event_and_target_exclusion(self):
        rid = self.add(_curve(0, dip=9), _signal(), _signal())
        for i in range(1, 17):
            self.add(_curve(i, dip=7))
        result = vet_field(self.rev, self.rows)
        self.assertEqual(set(result), {rid, self.rows[1]["id"]})
        json.dumps(result, allow_nan=False)
        evidence = result[rid]
        self.assertEqual(evidence["status"], "review")
        self.assertTrue(evidence["flags"])
        self.assertEqual(evidence["shared_exposures"]["reference_stars"], 16)
        event = evidence["shared_exposures"]["events"][0]["window"]
        self.assertGreater(event["median_directional_residual"], 5)
        self.assertEqual(event["agreeing_stars"], 16)
        self.assertEqual(event["trial_factor"], 4)
        self.assertAlmostEqual(event["nominal_sign_tail"], 2**-16)
        self.assertAlmostEqual(event["nominal_adjusted_tail"], 4 * 2**-16)
        self.assertEqual(evidence["ephemerides"]["matches"], [])

    def test_one_extreme_comparison_and_few_neighbors_do_not_drive_the_median(self):
        rid = self.add(_curve(0, dip=11), _signal())
        self.add(_curve(1, dip=1000))
        for i in range(2, 14):
            self.add(_curve(i))
        self.add(_curve(14, ra_offset=0.4, dip=20))
        item = vet_field(self.rev, self.rows)[rid]
        self.assertEqual(item["status"], "no_coincidence")
        self.assertEqual(item["flags"], [])
        self.assertEqual(item["shared_exposures"]["reference_stars"], 13)

    def test_one_contaminated_exposure_is_reported_without_diluting_in_the_window(self):
        for i in range(17):
            curve = _curve(i)
            middle = np.argmin(abs(curve.time - EPOCH))
            curve.flux[middle] -= 0.050
            if i:
                self.add(curve)
            else:
                rid = self.add(curve, _signal())
        item = vet_field(self.rev, self.rows)[rid]
        self.assertEqual(item["status"], "review")
        event = item["shared_exposures"]["events"][0]
        self.assertFalse(event["window"]["review"])
        self.assertTrue(event["target_peak"]["review"])
        self.assertAlmostEqual(event["target_peak"]["time"], EPOCH)
        self.assertEqual(event["target_peak"]["exposure_id"], "visit-35")

    def test_opposite_sign_and_unrelated_smooth_trends_are_quiet(self):
        rid = self.add(_curve(0, dip=10), _signal())
        for i in range(1, 17):
            curve = _curve(i, dip=-6)
            curve.flux[:] += 0.07 * (curve.time - EPOCH)
            self.add(curve)
        evidence = vet_field(self.rev, self.rows)[rid]
        self.assertEqual(evidence["status"], "no_coincidence")
        window = evidence["shared_exposures"]["events"][0]["window"]
        self.assertLess(window["median_directional_residual"], -3)

    def test_reused_ids_inconsistent_clocks_and_corrupt_input_are_excluded(self):
        target = _curve(0, dip=9)
        utc = target.time - 2400000.5
        target.extras["mjd_utc"] = utc
        rid = self.add(target, _signal())
        for i in range(1, 11):
            duplicated = _curve(i, dip=9)
            self.add(replace(duplicated, exposure_id=np.full(len(utc), "same")))
            bad_utc = _curve(10 + i, dip=9)
            bad_utc.extras["mid_mjd_utc"] = utc + 2 / 86400
            self.add(bad_utc)
            bad_tdb = _curve(20 + i, dip=9, seconds_offset=17)
            bad_tdb.extras["mjd_utc"] = utc
            self.add(bad_tdb)
            self.add(_curve(30 + i, dip=9, detector="WFI07"))
        broken = self.add(_curve(41, dip=9))
        source_path(self.rev, broken[6:22]).with_suffix(".npz").write_bytes(
            b"PK\x03\x04broken"
        )
        result = vet_field(self.rev, self.rows)[rid]
        self.assertEqual(result["status"], "insufficient_data")
        self.assertGreater(result["shared_exposures"]["unreadable_references"], 0)

    def test_no_cross_band_clock_detector_gaps_or_mismatched_ids(self):
        rid = self.add(_curve(0, dip=9), _signal())
        for i in range(1, 10):
            self.add(_curve(i, dip=9, band="F087"))
            self.add(_curve(i + 10, dip=9, system="JD_TDB"))
            self.add(_curve(i + 20, dip=9, detector=7))
            self.add(_curve(i + 30, dip=9, seconds_offset=12))
            unaligned = _curve(i + 40, dip=9)
            self.add(
                replace(
                    unaligned, exposure_id=np.char.add("other-", unaligned.exposure_id)
                )
            )
            bad = _curve(i + 50, dip=9)
            self.add(replace(bad, quality=abs(bad.time - EPOCH) < 0.08))
            self.add(_curve(i + 60, dip=9, ra_offset=3600 + 5 * i))
        item = vet_field(self.rev, self.rows)[rid]
        self.assertEqual(item["status"], "insufficient_data")
        self.assertFalse(item["flags"])
        self.assertEqual(item["shared_exposures"]["reference_stars"], 0)

    def test_target_gap_is_not_interpolated(self):
        curve = _curve(0, dip=9)
        t = curve.time - EPOCH
        rid = self.add(curve.subset((abs(t) < 0.055) | (abs(t) > 0.18)), _signal())
        for i in range(1, 17):
            self.add(_curve(i, dip=8))
        item = vet_field(self.rev, self.rows)[rid]
        self.assertEqual(item["status"], "insufficient_data")
        self.assertIn("continuous", item["shared_exposures"]["reason"])

    def test_missing_target_and_counterpart_are_explicit(self):
        a = self.add(_curve(0, dip=8), _signal())
        b = self.add(_curve(1, dip=8, ra_offset=0.4), _signal())
        source_path(self.rev, b[6:22]).with_suffix(".npz").unlink()
        out = vet_field(self.rev, self.rows)
        self.assertEqual(out[a]["ephemerides"]["status"], "insufficient_data")
        self.assertEqual(out[a]["ephemerides"]["unreadable_candidates"], 1)
        self.assertIn("verified", out[b]["shared_exposures"]["reason"])
        self.assertFalse(out[b]["flags"])

    def test_explicit_shared_exposures_without_coordinates(self):
        rid = self.add(_curve(0, dip=7, coords=False), _signal())
        for i in range(1, 13):
            self.add(_curve(i, dip=8, coords=False, seconds_offset=0.6))
            self.add(_curve(i + 20, dip=-7, coords=False, identified=False))
        item = vet_field(self.rev, self.rows)[rid]
        self.assertEqual(item["shared_exposures"]["reference_stars"], 12)
        self.assertEqual(item["status"], "review")
        self.assertEqual(item["ephemerides"]["status"], "insufficient_data")
        self.assertEqual(item["shared_exposures"]["time_only_matches"], 0)

    def test_a_reference_outage_cannot_supply_a_local_baseline(self):
        rid = self.add(_curve(0, dip=9), _signal())
        for i in range(1, 13):
            c = _curve(i, dip=9)
            delta = abs(c.time - EPOCH)
            # Both distant baselines contain enough points but a gap separates them.
            self.add(c.subset((delta < 0.051) | (delta > 0.15)))
        shared = vet_field(self.rev, self.rows)[rid]["shared_exposures"]
        self.assertEqual(shared["status"], "insufficient_data")
        self.assertEqual(shared["excluded_reference_windows"], 12)

    def test_time_only_matches_require_same_field(self):
        rid = self.add(_curve(0, dip=7, identified=False), _signal())
        for i in range(1, 13):
            self.add(_curve(i, dip=8, identified=False, seconds_offset=0.01))
            self.add(_curve(i + 20, dip=8, coords=False, identified=False))
        item = vet_field(self.rev, self.rows)[rid]
        self.assertEqual(item["shared_exposures"]["reference_stars"], 12)
        self.assertGreater(item["shared_exposures"]["time_only_matches"], 0)
        self.assertEqual(item["shared_exposures"]["shared_exposure_ids"], 0)
        self.assertEqual(item["status"], "review")

    def test_nearby_harmonic_across_ra_zero_requires_shared_measurements(self):
        a = self.add(_curve(0, dip=7, period=1), _signal("transit", period=1))
        b = self.add(
            _curve(1, dip=8, period=2, ra_offset=0.5), _signal("transit", period=2)
        )
        unrelated = _curve(2, dip=8, period=1, ra_offset=0.8)
        self.add(
            replace(
                unrelated, exposure_id=np.char.add("other-", unrelated.exposure_id)
            ),
            _signal("transit", period=1),
        )
        self.add(
            _curve(3, dip=8, period=1, epoch=EPOCH + 0.2, ra_offset=0.9),
            _signal("transit", EPOCH + 0.2, period=1),
        )
        outcome = vet_field(self.rev, self.rows)
        for target, other, ratio in ((a, b, [2, 1]), (b, a, [1, 2])):
            self.assertEqual(outcome[target]["status"], "review")
            (pair,) = outcome[target]["ephemerides"]["matches"]
            self.assertEqual(pair["result_id"], other)
            self.assertEqual(pair["period_ratio"], ratio)
            self.assertEqual(pair["relation"], "period_alias")
            self.assertEqual(pair["shared_events"], 3)
            self.assertAlmostEqual(pair["separation_arcsec"], 0.5)

    def test_distant_periodic_match_requires_two_independent_stars(self):
        rid = self.add(_curve(0, dip=8, period=1), _signal("transit", period=1))
        self.add(_curve(1, dip=7, period=1), _signal("transit", period=1))
        first = vet_field(self.rev, self.rows)[rid]
        self.assertFalse(first["flags"])
        self.assertEqual(first["ephemerides"]["independent_distant_matches"], 1)
        self.add(_curve(2, dip=7, period=2), _signal("transit", period=2))
        second = vet_field(self.rev, self.rows)[rid]
        self.assertEqual(second["status"], "review")
        self.assertEqual(second["ephemerides"]["independent_distant_matches"], 2)

    def test_predicted_but_unmeasured_events_do_not_establish_alias(self):
        a = self.add(_curve(0, dip=8, period=1), _signal("transit", period=1))
        other = _signal("transit", period=1)
        for event in other["events"][1:]:
            event["snr"] = 0.7
        b = self.add(_curve(1, dip=8, ra_offset=1.0), other)
        both = vet_field(self.rev, self.rows)
        self.assertFalse(both[a]["ephemerides"]["matches"])
        self.assertFalse(both[b]["ephemerides"]["matches"])

    def test_neighboring_isolated_dips_ignore_brightenings_and_different_filters(self):
        a = self.add(_curve(0, dip=8), _signal())
        b = self.add(_curve(1, dip=8, ra_offset=0.35), _signal())
        self.add(_curve(2, dip=-8, ra_offset=0.3), _signal("short_lens"))
        self.add(_curve(3, dip=8, ra_offset=0.6, band="F213"), _signal(band="F213"))
        (pair,) = vet_field(self.rev, self.rows)[a]["ephemerides"]["matches"]
        self.assertEqual(pair["result_id"], b)
        self.assertEqual(pair["relation"], "shared_window")

    def test_anomaly_sign_and_signed_difference_residuals(self):
        sig = _signal("microlensing", epoch=EPOCH + 2, duration=1.2)
        sig["anomalies"] = [
            {"epoch": EPOCH, "duration_hours": 2.4, "sign": "negative", "snr": 18}
        ]
        rid = self.add(_curve(0, dip=8), sig)
        for i in range(1, 13):
            c = _curve(i, dip=9)
            self.add(replace(c, flux_kind="difference", flux=c.flux - 1))
        item = vet_field(self.rev, self.rows)[rid]
        (anomaly,) = [
            e for e in item["shared_exposures"]["events"] if e["role"] == "anomaly"
        ]
        self.assertEqual(anomaly["sign"], "negative")
        self.assertTrue(anomaly["window"]["review"])

    def test_deterministic_bound_cancellation_and_missing_records(self):
        rid = self.add(_curve(0, dip=8), _signal())
        for i in range(1, 35):
            self.add(_curve(i))
        with patch("app.roman.field_vetting.load_curve", wraps=load_curve) as loader:
            first = vet_field(self.rev, self.rows, max_references=12)
            self.assertEqual(loader.call_count, 13)
        self.assertEqual(first, vet_field(self.rev, self.rows[::-1], max_references=12))
        self.assertEqual(vet_field(self.rev, self.rows[1:]), {})
        with self.assertRaisesRegex(RuntimeError, "cancel"):
            vet_field(self.rev, self.rows, cancel=lambda: self.fail_cancel())
        with self.assertRaises(ValueError):
            vet_field(self.rev, self.rows, max_references=0)
        source_path(self.rev, rid[6:22]).with_suffix(".json").unlink()
        self.assertEqual(
            vet_field(self.rev, self.rows)[rid]["status"], "insufficient_data"
        )

    @staticmethod
    def fail_cancel():
        raise RuntimeError("cancel")
