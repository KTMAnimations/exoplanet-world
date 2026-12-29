"""Ground transit planning uses only the local observer and the saved ephemeris."""

from __future__ import annotations

import csv
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy import units as u
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.time import Time
from astropy.utils import iers

from app.roman.observing_windows import _Observer, observing_windows
from app.roman.transit_vetting import prediction

_SITE = {"latitude_deg": -24.6, "longitude_east_deg": -70.4, "height_m": 2635}
_INTERVAL = {"start_utc": "2026-07-01T00:00:00Z", "end_utc": "2026-07-04T00:00:00Z"}
_SCHEMA = "roman-evidence-v1"


def _meta():
    return {
        "schema": _SCHEMA,
        "source": {"source_id": "star", "ra_deg": 268.3, "dec_deg": -29.25},
        "data_kind": "synthetic",
        "time_system": "BJD_TDB",
        "signal": {
            "kind": "transit",
            "source_id": "star",
            "time_system": "BJD_TDB",
            "epoch": 2461222.673241991,
            "period_days": 2,
            "duration_hours": 2,
            "baseline_end": 2461220.5,
            "fits": {"trapezoid": {"timing_cov_days2": [[1e-6, -1e-7], [-1e-7, 1e-7]]}},
        },
    }


def _write(path, meta, *, checksum=None):
    data = meta if isinstance(meta, bytes) else json.dumps(meta).encode()
    entry = {"sha256": checksum or hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    manifest = {"schema": _SCHEMA, "files": {"metadata.json": entry}}
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("metadata.json", data)
        z.writestr("manifest.json", json.dumps(manifest))
        z.writestr("replay.py", "raise RuntimeError('never execute bundled code')")


class ObservingWindowsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "candidate.zip"
        self.meta = _meta()

    def report(self, **options):
        _write(self.path, self.meta)
        return observing_windows(self.path, **{**_SITE, **_INTERVAL, **options})

    def test_builtin_reference_and_round_trip_without_network(self):
        # Independent Astropy Time.light_travel_time, get_sun and AltAz reference
        # for this site with pressure zero and the bundled Earth orientation.
        utc = Time(
            ["2026-07-01T03:00:00", "2026-07-01T04:00:00", "2026-07-01T05:00:00"]
        ).jd
        bjd = np.array([2461222.6315760487, 2461222.673241991, 2461222.714907917])
        initial = (iers.conf.auto_download, iers.conf.auto_max_age)
        with (
            patch("socket.socket.connect", side_effect=AssertionError("offline")),
            patch.object(
                iers.IERS_Auto, "open", side_effect=AssertionError("no auto table")
            ),
        ):
            site = EarthLocation.from_geodetic(-70.4 * u.deg, -24.6 * u.deg, 2635 * u.m)
            observer = _Observer(site, SkyCoord(268.3, -29.25, unit="deg"))
            np.testing.assert_allclose(observer.bjd(utc), bjd, atol=3e-9, rtol=0)
            np.testing.assert_allclose(observer.utc(bjd), utc, atol=3e-9, rtol=0)
            target, sun = observer.altitudes(utc)
            np.testing.assert_allclose(
                target, [75.90074446, 85.34296421, 75.73537279], atol=0.001
            )
            np.testing.assert_allclose(
                sun, [-65.88773678, -79.50998125, -86.35014345], atol=0.001
            )
            observer.table = observer.table[:10]
            self.assertTrue(np.isfinite(observer.bjd(utc)).all())
            self.assertEqual(observer.status, "nearest_available")
            report = self.report()
        self.assertEqual(initial, (iers.conf.auto_download, iers.conf.auto_max_age))
        self.assertEqual(report["fit"], "discovery")
        self.assertEqual(report["data_kind"], "synthetic")
        first, second = report["windows"]
        self.assertEqual(first["mid_utc"], "2026-07-01T04:00:00.000Z")
        self.assertAlmostEqual(first["min_target_alt_deg"], 74.82144, places=3)
        self.assertAlmostEqual(first["max_sun_alt_deg"], -64.90638, places=3)
        self.assertTrue(first["timing_resolved"] and first["after_fit_baseline"])
        self.assertGreaterEqual(first["samples"], 27)
        self.assertAlmostEqual(second["timing_sigma_minutes"], 1440 * np.sqrt(9e-7))
        for row in report["windows"]:
            p = prediction(self.meta["signal"], row["cycle"])
            times = Time(
                [row[k] for k in ("start_utc", "mid_utc", "end_utc")], format="isot"
            ).jd
            expected = [p["start"], p["epoch"], p["end"]]
            np.testing.assert_allclose(
                observer.bjd(times), expected, rtol=0, atol=0.0007 / 86400
            )
        json.dumps(report, allow_nan=False)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_explicit_refinement_and_half_open_selection(self):
        with self.assertRaisesRegex(ValueError, "refined"):
            self.report(refined=True)
        fit = {
            **self.meta["signal"],
            "epoch": 2461222.773241991,
            "baseline_end": 2461222.9,
        }
        self.meta["context"] = {"refinement": {"status": "fitted", "signal": fit}}
        end = "2026-07-01T04:00:00Z"
        self.assertEqual(self.report(end_utc=end)["windows"], [])
        original = self.report(start_utc=end)["windows"][0]
        self.assertFalse(original["fully_in_interval"])
        result = self.report(refined=True)
        self.assertEqual(result["fit"], "refined")
        self.assertEqual(result["windows"][0]["mid_bjd_tdb"], fit["epoch"])
        self.assertFalse(result["windows"][0]["after_fit_baseline"])
        self.assertNotEqual(result["windows"][0]["mid_utc"], original["mid_utc"])
        fit["source_id"] = "other"
        with self.assertRaisesRegex(ValueError, "source"):
            self.report(refined=True)

    def test_unresolved_timing_stays_visible_and_never_uses_stale_predictions(self):
        s = self.meta["signal"]
        s["predictions"] = [{"epoch": 0}]
        s.pop("fits")
        s["epoch_err_days"] = 0.01
        w = self.report()["windows"][0]
        self.assertFalse(w["timing_resolved"])
        self.assertIsNone(w["timing_sigma_minutes"])
        self.assertEqual(w["timing_status"], "duration_only")
        s["fits"] = {"timing_grid": {"timing_second_moment_days2": [[0.16, 0], [0, 0]]}}
        w = self.report()["windows"][0]
        self.assertEqual(w["timing_status"], "overlapping_cycles")
        self.assertFalse(w["timing_resolved"])
        self.assertAlmostEqual(w["timing_sigma_minutes"], 576)
        self.assertGreater(w["max_sun_alt_deg"], 0)
        self.assertLess(w["min_target_alt_deg"], 0)

    def test_reject_ambiguous_data_and_invalid_sites(self):
        for section, key, value in (
            ("source", "ra_deg", None),
            ("source", "ra_deg", 999),
            ("source", "dec_deg", 90.5),
            ("source", "dec_deg", float("nan")),
            ("signal", "source_id", "other"),
            ("signal", "kind", "single_dip"),
            ("signal", "period_days", None),
            ("signal", "duration_hours", 100),
            ("signal", "period_days", True),
            ("signal", "epoch", 61000),
            ("signal", "time_system", "MJD_UTC"),
            ("signal", "fits", {"trapezoid": {"timing_cov_days2": [[1, 2], [2, 1]]}}),
        ):
            with (
                self.subTest(section=section, key=key, value=value),
                self.assertRaises(ValueError),
            ):
                self.meta = _meta()
                self.meta[section][key] = value
                self.report()
        self.meta = _meta()
        self.meta["time_system"] = "JD_TDB"
        with self.assertRaisesRegex(ValueError, "BJD_TDB"):
            self.report()
        self.meta = _meta()
        for patch_value in (
            {"latitude_deg": 91},
            {"longitude_east_deg": -182},
            {"height_m": np.inf},
            {"start_utc": "2026-07-01T00:00:00"},
            {"end_utc": _INTERVAL["start_utc"]},
            {"end_utc": "2026-09-01T00:00:00Z"},
            {"refined": "false"},
        ):
            with self.subTest(patch=patch_value), self.assertRaises(ValueError):
                self.report(**patch_value)
        self.meta["signal"].update(period_days=0.00001, duration_hours=0.00001)
        with self.assertRaisesRegex(ValueError, "Too many"):
            self.report()

    def test_metadata_integrity_and_bounded_read(self):
        for obj, checksum in (
            (self.meta, "bad"),
            (b'{"schema":1,"schema":2}', None),
            (b"X" * (4 * 1024**2 + 1), None),
        ):
            _write(self.path, obj, checksum=checksum)
            with self.assertRaises(ValueError):
                observing_windows(self.path, **_SITE, **_INTERVAL)
        _write(self.path, self.meta)
        with zipfile.ZipFile(self.path, "a") as archive:
            archive.writestr("other/metadata.json", b"{}")
        with self.assertRaises(ValueError):
            observing_windows(self.path, **_SITE, **_INTERVAL)
        self.path.write_bytes(b"not a real ZIP " * 10)
        with self.assertRaises(ValueError):
            observing_windows(self.path, **_SITE, **_INTERVAL)

    def test_cli_csv_protects_existing_files(self):
        _write(self.path, self.meta)
        script = Path(__file__).resolve().parents[3] / "scripts" / "roman-windows.py"
        destination = self.path.with_suffix(".csv")
        args = [
            sys.executable,
            str(script),
            str(self.path),
            "--format",
            "csv",
            "-o",
            str(destination),
        ]
        for name, value in {**_SITE, **_INTERVAL}.items():
            args.extend(["--" + name.replace("_", "-"), str(value)])
        subprocess.run(args, capture_output=True, check=True, text=True, timeout=120)
        with destination.open() as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["mid_utc"], "2026-07-01T04:00:00.000Z")
        self.assertEqual(rows[1]["cycle"], "1")
        before = destination.read_bytes()
        result = subprocess.run(args, capture_output=True, timeout=120)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(destination.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
