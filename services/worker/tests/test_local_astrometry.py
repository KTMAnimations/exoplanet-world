import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event, Timer
from unittest.mock import patch

import numpy as np
from astropy.io import fits
from astropy.wcs import Sip, WCS

from app import local_astrometry


class LocalAstrometryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.indexes = self.root / "indexes with spaces"
        self.indexes.mkdir()
        fits.PrimaryHDU().writeto(self.indexes / "index-4208.fits")
        self.executable = self.root / "solve-field"
        self.fixture = self.root / "fixture.wcs"
        self.records = self.root / "calls.json"
        self.child_pid = self.root / "child.pid"
        self.wcs = WCS(naxis=2)
        self.wcs.wcs.crpix = [40.5, 30.5]
        self.wcs.wcs.cdelt = [-.005, .005]
        self.wcs.wcs.crval = [15, 20]
        self.wcs.wcs.ctype = ["RA---TAN-SIP", "DEC--TAN-SIP"]
        a, b = np.zeros((3, 3)), np.zeros((3, 3))
        a[2, 0], b[0, 2] = 1e-5, -2e-5
        self.wcs.sip = Sip(a, b, None, None, self.wcs.wcs.crpix)
        self._write_fixture()
        self._program("""
shutil.copyfile(fixture, wcs)
solved.write_bytes(b'\\x01')
print('Matched ' + str(image) + ' using ' + str(indexes))
""")
        self.environment = patch.dict(os.environ, {
            "EXOPLANET_WORLD_SOLVE_FIELD_EXE": str(self.executable),
            "EXOPLANET_WORLD_ASTROMETRY_INDEX": str(self.indexes),
            "LOCAL_ASTROMETRY_TEST_SECRET": "must-not-reach-engine",
        })
        self.environment.start()
        image = fits.PrimaryHDU(np.ones((60, 80), dtype=np.float32))
        image.header["OBSERVER"] = "private-sky-user"
        image.header["API_KEY"] = "very-secret"
        buffer = io.BytesIO()
        image.writeto(buffer)
        self.content = buffer.getvalue()

    def tearDown(self):
        self.environment.stop()
        self.temporary.cleanup()

    def _write_fixture(self, **changes):
        header = self.wcs.to_header(relax=True)
        header["IMAGEW"], header["IMAGEH"] = 80, 60
        for key, value in changes.items():
            header[key] = value
        fits.PrimaryHDU(header=header).writeto(self.fixture, overwrite=True)

    def _program(self, body):
        prefix = f"#!{sys.executable}\n" + """
import json, os, shutil, signal, subprocess, sys, time
from pathlib import Path
""" + f"""
records = Path({str(self.records)!r})
fixture = Path({str(self.fixture)!r})
indexes = Path({str(self.indexes)!r})
child_pid = Path({str(self.child_pid)!r})
args = sys.argv[1:]
image = Path(args[-1])
wcs = Path(args[args.index('--wcs') + 1])
solved = Path(args[args.index('--solved') + 1])
calls = json.loads(records.read_text()) if records.exists() else []
calls.append({{'args': args, 'config': Path(args[args.index('--config') + 1]).read_text(),
              'private_header': b'private-sky-user' in image.read_bytes() or b'very-secret' in image.read_bytes(),
              'secret_environment': 'LOCAL_ASTROMETRY_TEST_SECRET' in os.environ}})
records.write_text(json.dumps(calls))
"""
        self.executable.write_text(prefix + body)
        self.executable.chmod(0o755)

    def _solve(self, hints=None, event=None, progress=None, timeout=5, **options):
        return local_astrometry.solve(self.content, self.root, 80, 60, hints or {},
                                      event or Event(), progress or (lambda _: None), timeout_seconds=timeout, **options)

    def test_configuration_requires_executable_and_real_index_file(self):
        self.assertEqual(local_astrometry.configuration(), (self.executable.resolve(), self.indexes.resolve()))
        (self.indexes / "index-4208.fits").unlink()
        (self.indexes / "index-directory.fits").mkdir()
        (self.indexes / "index-placeholder.fits").write_bytes(b"not fits" * 500)
        self.assertIsNone(local_astrometry.configuration())
        fits.PrimaryHDU().writeto(self.indexes / "index-4208.fits")
        self.executable.chmod(0o644)
        self.assertIsNone(local_astrometry.configuration())

    def test_added_index_folder_is_searched_too(self):
        extra = self.root / "indexes-5202"
        extra.mkdir()
        fits.PrimaryHDU().writeto(extra / "index-5202-00.fits")
        empty = self.root / "not-installed"
        with patch.dict(os.environ, {"EXOPLANET_WORLD_ASTROMETRY_INDEX": os.pathsep.join([str(self.indexes), str(extra), str(empty)])}):
            self.assertEqual(local_astrometry.configuration(), (self.executable.resolve(), self.indexes.resolve()))
            logs = []
            self._solve(progress=logs.append)
        config = json.loads(self.records.read_text())[0]["config"]
        self.assertIn(f"add_path {self.indexes.resolve()}\n", config)
        self.assertIn(f"add_path {extra.resolve()}\n", config)
        self.assertNotIn(str(empty), config)
        self.assertNotIn(str(extra), logs[-1])

    def test_default_executable_can_be_discovered_on_path(self):
        with patch.dict(os.environ, {"EXOPLANET_WORLD_SOLVE_FIELD_EXE": ""}), patch.object(local_astrometry.shutil, "which", return_value=str(self.executable)):
            with patch.object(local_astrometry.Path, "is_file", autospec=True, side_effect=lambda path: path != Path("/usr/bin/solve-field") and path.exists()):
                self.assertEqual(local_astrometry.configuration()[0], self.executable.resolve())

    def test_success_preserves_sip_strips_private_headers_and_uses_safe_cli(self):
        logs = []
        result = self._solve({"scale_units": "arcsecperpix", "scale_est": 18,
                              "center_ra": 15, "center_dec": 20, "radius": 2}, progress=logs.append)
        call = json.loads(self.records.read_text())[0]
        args = call["args"]
        self.assertEqual(float(args[args.index("--ra") + 1]), 15)
        self.assertEqual(float(args[args.index("--dec") + 1]), 20)
        self.assertEqual(float(args[args.index("--scale-low") + 1]), 13.5)
        self.assertEqual(float(args[args.index("--scale-high") + 1]), 22.5)
        self.assertEqual(args[args.index("--tweak-order") + 1], "2")
        self.assertEqual(args[args.index("--new-fits") + 1], "none")
        self.assertIn("--no-verify", args)
        self.assertIn("--no-plots", args)
        self.assertNotIn("--no-tweak", args)
        self.assertNotIn("--downsample", args)
        self.assertFalse(call["private_header"])
        self.assertFalse(call["secret_environment"])
        self.assertIn(f"add_path {self.indexes.resolve()}", call["config"])
        self.assertIn("autoindex", call["config"])
        self.assertNotIn("inparallel", call["config"])
        self.assertNotIn(str(self.root), logs[-1])
        self.assertIn("Matched", logs[-1])
        self.assertFalse(list(self.root.glob(".local-astrometry-*")))
        with fits.open(io.BytesIO(result)) as hdul:
            self.assertIsNone(hdul[0].data)
            self.assertEqual(hdul[0].header["IMAGEW"], 80)
            restored = WCS(hdul[0].header)
            self.assertIsNotNone(restored.sip)
            self.assertAlmostEqual(restored.sip.a[2, 0], 1e-5)
            points = np.array([[0, 0], [39.5, 29.5], [79, 59]])
            np.testing.assert_allclose(restored.all_pix2world(points, 0), self.wcs.all_pix2world(points, 0), atol=1e-10)

    def test_incorrect_hints_relax_scale_then_position_before_blind_success(self):
        self._program("""
if '--ra' not in args and '--scale-low' not in args:
    shutil.copyfile(fixture, wcs)
    solved.write_bytes(b'\\x01')
""")
        self._solve({"scale_lower": 2, "scale_upper": 3, "center_ra": 15, "center_dec": 20, "radius": 2})
        calls = json.loads(self.records.read_text())
        self.assertEqual(len(calls), 3)
        self.assertIn("--scale-low", calls[0]["args"])
        self.assertIn("--ra", calls[0]["args"])
        self.assertNotIn("--scale-low", calls[1]["args"])
        self.assertIn("--ra", calls[1]["args"])
        self.assertNotIn("--ra", calls[2]["args"])
        self.assertNotIn("--scale-low", calls[2]["args"])

    def test_confirmed_pointing_relaxes_scale_without_scanning_the_sky(self):
        self._program("pass")
        hints = {"scale_est": .154, "center_ra": 15, "center_dec": 20, "radius": 2}
        with self.assertRaisesRegex(local_astrometry.LocalAstrometryError, "could not match"):
            self._solve(hints, timeout=300, allow_blind=False)
        args = [call["args"] for call in json.loads(self.records.read_text())]
        self.assertEqual([a[a.index("--cpulimit") + 1] for a in args], ["90", "30"])
        self.assertTrue(all("--ra" in a and "--dec" in a for a in args))
        self.assertEqual(["--scale-low" in a for a in args], [True, False])
        for invalid in ({"center_ra": -1}, {"scale_est": 0}, {"scale_err": 100}):
            self.assertEqual(local_astrometry._attempts({**hints, **invalid}, allow_blind=False)[-1], [])

    def test_the_frames_own_header_position_is_offered_for_star_verification_first(self):
        self._program("""
if '--verify' in args:
    candidate = Path(args[args.index('--verify') + 1]).read_bytes()
    calls[-1]['candidate'] = {key: key.encode() in candidate for key in ('CRVAL1', 'CD1_2', 'IMAGEW', 'OBSERVER')}
    records.write_text(json.dumps(calls))
""")
        position = {"wcs_crval1": 175.5452, "wcs_crval2": 26.7398, "wcs_crpix1": 257., "wcs_crpix2": 257.,
                    "wcs_cd11": 3.2e-5, "wcs_cd12": -2.96e-4, "wcs_cd21": -2.95e-4, "wcs_cd22": -3.2e-5}
        with self.assertRaises(local_astrometry.LocalAstrometryError):
            self._solve({"scale_lower": .8, "scale_upper": 1.3, "center_ra": 175.5, "center_dec": 26.7, "radius": 2, **position})
        calls = json.loads(self.records.read_text())
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0]["candidate"], {"CRVAL1": True, "CD1_2": True, "IMAGEW": True, "OBSERVER": False})
        self.assertTrue(all("--verify" not in call["args"] for call in calls[1:]), "Only the first attempt tests the header position")
        self.assertTrue(all("--no-verify" in call["args"] for call in calls), "The uploaded image itself never carries a WCS")
        for bad in ({**position, "wcs_crval2": 120.}, {**position, "wcs_cd11": float("nan")}, {**position, "wcs_cd11": 0., "wcs_cd12": 0.},
                    {key: value for key, value in position.items() if key != "wcs_crpix2"}):
            self.records.unlink()
            with self.assertRaises(local_astrometry.LocalAstrometryError):
                self._solve(bad)
            self.assertTrue(all("--verify" not in call["args"] for call in json.loads(self.records.read_text())))

    def test_invalid_hints_cannot_poison_the_unconstrained_attempt(self):
        self._solve({"scale_lower": float("nan"), "scale_upper": -1, "center_ra": "private", "center_dec": 99})
        calls = json.loads(self.records.read_text())
        self.assertEqual(len(calls), 1)
        self.assertNotIn("--scale-low", calls[0]["args"])
        self.assertNotIn("--ra", calls[0]["args"])

    def test_exit_zero_or_wcs_without_solved_marker_is_not_success(self):
        self._program("shutil.copyfile(fixture, wcs)\n")
        with self.assertRaisesRegex(local_astrometry.LocalAstrometryError, "could not match"):
            self._solve()

    def test_invalid_wcs_or_different_dimensions_never_count_as_success(self):
        for change in ({"IMAGEW": 81}, {"CD1_1": 0., "CD1_2": 0., "CD2_1": 0., "CD2_2": 0.}, {"A_2_0": 1e4}):
            self._write_fixture(**change)
            with self.assertRaises(local_astrometry.LocalAstrometryError):
                self._solve()
        self.assertFalse(list(self.root.glob(".local-astrometry-*")))

    def test_input_dimensions_checked_before_starting_engine(self):
        with self.assertRaisesRegex(local_astrometry.LocalAstrometryError, "could not read"):
            local_astrometry.solve(self.content, self.root, 81, 60, {}, Event(), lambda _: None)
        self.assertFalse(self.records.exists())

    def test_timed_out_hints_leave_budget_for_blind_fallback(self):
        self._program("""
if '--ra' in args or '--scale-low' in args:
    time.sleep(30)
else:
    shutil.copyfile(fixture, wcs)
    solved.write_bytes(b'\\x01')
""")
        start = time.monotonic()
        self._solve({"scale_lower": 2, "scale_upper": 3, "center_ra": 15, "center_dec": 20}, timeout=2)
        self.assertEqual(len(json.loads(self.records.read_text())), 3)
        self.assertLess(time.monotonic() - start, 2.5)

    def test_position_only_hint_gets_time_to_search_multiple_index_scales(self):
        self._solve({"center_ra": 15, "center_dec": 20}, timeout=300)
        args = json.loads(self.records.read_text())[0]["args"]
        self.assertEqual(args[args.index("--cpulimit") + 1], "120")
        self.assertIn("--ra", args)
        self.assertNotIn("--scale-low", args)

    def test_position_and_scale_hint_gets_most_of_the_budget_first(self):
        self._solve({"scale_est": .401, "scale_err": 25, "center_ra": 15, "center_dec": 20}, timeout=300)
        args = json.loads(self.records.read_text())[0]["args"]
        self.assertEqual(args[args.index("--cpulimit") + 1], "90")
        self.assertIn("--scale-low", args)

    def test_timeout_is_one_total_budget_and_removes_temporary_files(self):
        self._program("time.sleep(30)\n")
        start = time.monotonic()
        with self.assertRaisesRegex(local_astrometry.LocalAstrometryError, "time limit"):
            self._solve({"scale_lower": 2, "scale_upper": 3, "center_ra": 15, "center_dec": 20}, timeout=.8)
        self.assertLess(time.monotonic() - start, 1.5)
        self.assertFalse(list(self.root.glob(".local-astrometry-*")))

    @unittest.skipUnless(hasattr(os, "killpg"), "requires POSIX process groups")
    def test_cancellation_kills_child_engine_even_when_it_ignores_sigterm(self):
        self._program("""
child = subprocess.Popen([sys.executable, '-c', 'import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)'])
child_pid.write_text(str(child.pid))
time.sleep(30)
""")
        event = Event()
        timer = Timer(.4, event.set)
        timer.start()
        try:
            with self.assertRaises(InterruptedError):
                self._solve(event=event)
        finally:
            timer.join()
        pid = int(self.child_pid.read_text())
        #killed orphan may stay zombie briefly
        import subprocess
        result = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
        self.assertTrue(result.returncode != 0 or result.stdout.strip().startswith("Z"), result.stdout)
        self.assertFalse(list(self.root.glob(".local-astrometry-*")))

    def test_logs_remain_bounded_and_redact_credential_lines(self):
        self._program("""
print('x' * 150000)
print('api_key=private-credential')
print('Using ' + str(indexes))
shutil.copyfile(fixture, wcs)
solved.write_bytes(b'\\x01')
""")
        logs = []
        self._solve(progress=logs.append)
        self.assertLessEqual(len(logs[-1]), 20000)
        self.assertNotIn("private-credential", logs[-1])
        self.assertNotIn(str(self.indexes), logs[-1])
        self.assertIn("[redacted]", logs[-1])


class HeaderPositionTests(unittest.TestCase):
    def test_a_header_wcs_gives_eight_numbers_and_anything_unusable_gives_none(self):
        from app.astrometry import HEADER_WCS_KEYS, header_wcs_hints
        header = fits.Header()
        header["CTYPE1"], header["CTYPE2"] = "RA---TAN", "DEC--TAN"
        header["CRVAL1"], header["CRVAL2"], header["CRPIX1"], header["CRPIX2"] = 175.5452, 26.7398, 257., 257.
        header["CD1_1"], header["CD1_2"], header["CD2_1"], header["CD2_2"] = 3.2e-5, -2.96e-4, -2.95e-4, -3.2e-5
        found = header_wcs_hints(header)
        self.assertEqual(tuple(found), HEADER_WCS_KEYS)
        self.assertAlmostEqual(found["wcs_crval1"], 175.5452)
        self.assertAlmostEqual(found["wcs_cd12"], -2.96e-4)
        self.assertTrue(all(type(value) is float for value in found.values()))
        self.assertEqual(header_wcs_hints(fits.Header()), {})
        projected = header.copy()
        projected["CTYPE1"], projected["CTYPE2"] = "RA---SIN", "DEC--SIN"
        self.assertEqual(header_wcs_hints(projected), {})
        flat = header.copy()
        for key in ("CD1_1", "CD1_2", "CD2_1", "CD2_2"):
            flat[key] = 0.
        self.assertEqual(header_wcs_hints(flat), {})


if __name__ == "__main__":
    unittest.main()
