import ast
import importlib.util
import unittest
from pathlib import Path

from astropy.io import fits
from astropy.time import Time

from app.exposure_timing import exposure_midpoint, midpoint_header
from app.inspector import _frame_time


class ExposureTimingTests(unittest.TestCase):
    def header(self, comment="", **values):
        header = fits.Header({"DATE-OBS": "2021-06-12T00:09:27.187-0700", "EXPTIME": 60.})
        header.comments["DATE-OBS"] = comment
        for key, value in values.items():
            header[key] = value
        return header

    def test_start_comments_and_fits_default_add_half_exposure(self):
        for comment in ("start of exposure", "Start date & time of observation, LT", "START OF EXPOSURE", ""):
            with self.subTest(comment=comment):
                timing = exposure_midpoint(self.header(comment))
                self.assertEqual(timing.time.utc.isot, "2021-06-12T07:09:57.187")
                self.assertEqual(timing.offset_seconds, 30.)
                self.assertAlmostEqual(_frame_time(self.header(comment)), timing.time.utc.jd)

    def test_microobservatory_prefers_precise_utc_over_rounded_mjd(self):
        header = self.header("Start date", **{"UT-OBS": "2021-06-12T07:09:27.187-0000", "MJD-OBS": 59377.298})
        header.comments["UT-OBS"] = "Universal Time at Start of obs."
        timing = exposure_midpoint(header)
        self.assertEqual(timing.source_key, "UT-OBS")
        self.assertEqual(timing.time.utc.isot, "2021-06-12T07:09:57.187")

    def test_midpoint_is_not_shifted_and_end_is_shifted_back(self):
        for comment, offset in (("Exposure midpoint", 0), ("Middle of exposure", 0), ("End of exposure", -30)):
            with self.subTest(comment=comment):
                self.assertEqual(exposure_midpoint(self.header(comment)).offset_seconds, offset)
        self.assertEqual(exposure_midpoint(self.header(**{"DATE-AVG": "2021-06-12T07:09:57.187"})).offset_seconds, 0)

    def test_timepixr_and_time_scale_are_respected(self):
        timing = exposure_midpoint(self.header("start", TIMEPIXR=.5))
        self.assertEqual(timing.offset_seconds, 0)
        self.assertEqual(exposure_midpoint(self.header(TIMEPIXR=1)).offset_seconds, -30)
        self.assertEqual(exposure_midpoint(self.header(TIMESYS="TAI", **{"DATE-OBS": "2021-06-12T07:10:04.187"})).time.utc.isot,
                         "2021-06-12T07:09:57.187")

    def test_missing_exposure_or_ambiguous_bjd_is_not_guessed(self):
        header = self.header()
        del header["EXPTIME"]
        with self.assertRaisesRegex(ValueError, "valid exposure"):
            exposure_midpoint(header)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            exposure_midpoint(self.header(BJD=2459377.8))
        with self.assertRaises(ValueError):
            exposure_midpoint(self.header(TIMEPIXR=2))

    def test_rise_uses_topocentric_midpoint_even_with_bjd_and_stale_telescope_state(self):
        header = self.header(**{"DATE-OBS": "2010-11-23T21:25:20.468", "EXPTIME": 15.,
                                "ORIGIN": "Liverpool JMU", "TELESCOP": "Liverpool Telescope",
                                "INSTRUME": "RISE", "AIRMASS": 1.0069, "TELALT": 83.3,
                                "DATE-BEG": "2010-11-23T21:25:20.468",
                                "BJD_TDB": 2455524.39740868})
        before = header.tostring()
        timing = exposure_midpoint(header)
        self.assertEqual(timing.time.utc.isot, "2010-11-23T21:25:27.968")
        staged = midpoint_header(header, timing)
        for name in ("AIRMASS", "TELALT", "BJD_TDB"):
            self.assertNotIn(name, staged)
        self.assertEqual(exposure_midpoint(staged).time.utc.jd, timing.time.utc.jd)
        self.assertEqual(header.tostring(), before)

    def test_normalized_header_retains_submillisecond_precision(self):
        header = self.header(**{"DATE-OBS": "2021-06-12T07:09:27.187123456"})
        staged = midpoint_header(header, exposure_midpoint(header))
        self.assertEqual(staged["UT-OBS"], "2021-06-12T07:09:57.187123456")

    def test_normalized_copy_is_idempotent_and_preserves_bjd_tdb(self):
        for header in (self.header(), self.header(BJD_TDB=2459377.8)):
            before = header.tostring()
            timing = exposure_midpoint(header)
            normalized = midpoint_header(header, timing)
            self.assertEqual(header.tostring(), before)
            self.assertEqual(exposure_midpoint(normalized).offset_seconds, 0)
            self.assertAlmostEqual(exposure_midpoint(normalized).time.jd, timing.time.jd)
            if "BJD_TDB" in header:
                self.assertEqual(normalized["BJD_TDB"], header["BJD_TDB"])

    def test_real_exotic_timestamp_reader_does_not_shift_staged_midpoint_again(self):
        # Execute just the installed engine's timing functions, without importing
        # EXOTIC (which downloads scientific caches during module import).
        spec = importlib.util.find_spec("exotic")
        source = Path(spec.origin).parent / "exotic.py"
        tree = ast.parse(source.read_text())
        names = {"exp_offset", "ut_date", "julian_date", "get_exp_time", "img_time_jd"}
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
        from dateutil import parser
        namespace = {"Time": Time, "dup": parser}
        exec(compile(ast.Module(body=functions, type_ignores=[]), str(source), "exec"), namespace)
        header = self.header("Start of exposure")
        timing = exposure_midpoint(header)
        staged = midpoint_header(header, timing)
        self.assertAlmostEqual(namespace["img_time_jd"](staged), timing.time.utc.jd, places=9)


if __name__ == "__main__":
    unittest.main()
