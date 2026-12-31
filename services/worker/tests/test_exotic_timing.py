import io
from contextlib import redirect_stdout
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import warnings

import astropy
from astropy import coordinates
from astropy.coordinates import get_body_barycentric_posvel, solar_system, solar_system_ephemeris as state

from app import exotic_timing
from app.exotic_startup import startup_progress


def _single(time, ephemeris="de430"):
    return get_body_barycentric_posvel("earth", time, ephemeris=ephemeris)


_JDUTC_to_BJDTDB = _single


def _convert(times, ephemeris="de430"):
    if not times:
        raise ValueError("invalid times")
    return [_JDUTC_to_BJDTDB(t, ephemeris) for t in times]


class TimingTests(TestCase):
    def setUp(self):
        self.files = []
        self.calls = []

        def load(name):
            if name == "builtin":
                return None
            self.files.append(io.BytesIO())
            return SimpleNamespace(daf=SimpleNamespace(file=self.files[-1]))

        def position(body, time, ephemeris=None):
            self.calls.append((body, time, ephemeris, state._value))
            if time == "raise":
                raise ArithmeticError("ephemeris failure")
            if time == "warn":
                warnings.warn("time outside range", RuntimeWarning)
            return time

        self.open = Mock(side_effect=load)
        self.tdb = SimpleNamespace(JDUTC_to_BJDTDB=_convert, _JDUTC_to_BJDTDB=_single,
                                   get_body_barycentric_posvel=position)
        self.library = SimpleNamespace(__version__="0.4.4", utc_tdb=self.tdb)
        self.namespace = {"JDUTC_to_BJDTDB": _convert, "corruption_check": list,
                          "img_time_bjd_tdb": lambda time: self.namespace["JDUTC_to_BJDTDB"]([time])[0]}
        for target in (patch.object(exotic_timing, "sys", SimpleNamespace(platform="emscripten")),
                       patch.dict(sys.modules, barycorrpy=self.library), patch.object(astropy, "__version__", "6.0.1"),
                       patch.object(state, "_kernel", None), patch.object(state, "_value", "builtin"),
                       patch.object(solar_system, "_get_kernel", self.open),
                       patch.object(coordinates, "get_body_barycentric_posvel", position)):
            target.start()
            self.addCleanup(target.stop)

    def test_only_requested_ephemeris_opens_once_until_timestamp_pass_finishes(self):
        with redirect_stdout(io.StringIO()), startup_progress(self.namespace):
            self.namespace["corruption_check"](["a", "b"])
            self.assertFalse(self.files)
            self.assertEqual(self.namespace["img_time_bjd_tdb"](1.5), 1.5)
            self.assertEqual(state._value, "builtin")
            self.assertFalse(self.files[0].closed)
            with self.assertWarnsRegex(RuntimeWarning, "time outside range"):
                self.assertEqual(self.namespace["img_time_bjd_tdb"]("warn"), "warn")
            self.assertIsNone(state._kernel)
            self.assertIs(self.namespace["JDUTC_to_BJDTDB"], _convert)
        self.assertEqual(len(self.files), 1)
        self.assertTrue(self.files[0].closed)
        self.assertEqual(self.calls, [("earth", t, "de430", "de430") for t in (1.5, "warn")])
        self.assertIs(self.tdb.JDUTC_to_BJDTDB, _convert)

    def test_other_requests_and_invalid_input_never_open_the_kernel(self):
        with startup_progress(self.namespace):
            convert = self.namespace["JDUTC_to_BJDTDB"]
            with self.assertRaisesRegex(ValueError, "invalid times"):
                convert([])
            self.assertEqual(convert([7], ephemeris="builtin"), [7])
        self.assertFalse(self.files)
        self.assertEqual(self.calls, [("earth", 7, "builtin", "builtin")])

    def test_solver_error_releases_kernel_before_fallback_and_retries_cleanly(self):
        with startup_progress(self.namespace):
            convert = self.namespace["JDUTC_to_BJDTDB"]
            with self.assertRaisesRegex(ArithmeticError, "ephemeris failure"):
                convert(["raise"])
            self.assertEqual(state._value, "builtin")
            self.assertIsNone(state._kernel)
            self.assertTrue(self.files[0].closed)
            self.assertEqual(convert([4]), [4])
        self.assertEqual(len(self.files), 2)
        self.assertTrue(self.files[1].closed)
        self.assertIs(self.namespace["JDUTC_to_BJDTDB"], _convert)

    def test_missing_kernel_and_early_exit_restore_original_state(self):
        self.open.side_effect = OSError("missing ephemeris")
        with self.assertRaisesRegex(OSError, "missing ephemeris"), startup_progress(self.namespace):
            self.namespace["JDUTC_to_BJDTDB"]([2])
        self.open.assert_called_once_with("de430")
        self.assertEqual(state._value, "builtin")
        self.assertIsNone(state._kernel)
        self.assertIs(self.namespace["JDUTC_to_BJDTDB"], _convert)

    def test_unknown_versions_native_hosts_and_prior_ephemerides_stay_untouched(self):
        for different in (patch.object(astropy, "__version__", "7"), patch.object(self.library, "__version__", "1"),
                          patch.object(exotic_timing.sys, "platform", "linux"),
                          patch.object(state, "_value", "de432s"), patch.object(state, "_kernel", object())):
            with different, startup_progress(self.namespace):
                self.assertIs(self.namespace["JDUTC_to_BJDTDB"], _convert)
        self.open.assert_not_called()
