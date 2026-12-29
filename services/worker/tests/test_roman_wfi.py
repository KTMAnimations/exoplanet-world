"""Offline WFI L2, GWCS and Roman clock tests. Real-file regression is opt-in."""

from dataclasses import replace
import json
import os
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest

import asdf
from astropy import units as u
from astropy.coordinates import ICRS, SkyCoord
from astropy.modeling import models
from astropy.time import Time, TimeDelta
from gwcs import WCS
from gwcs.coordinate_frames import CelestialFrame, Frame2D
import numpy as np

from app.roman.archive import Product
from app.roman.wfi import ExposureTiming, FrameError, read_frame


def timing_metadata():
    # Real MAST metadata for the WFI06 product identified in docs/roman-wfi.md.
    return {
        "exposure": {
            "start_time": "2026-09-29T20:13:59.8370000",
            "end_time": "2026-09-29T20:15:09.4120000",
        },
        "ephemeris": {
            "ephemeris_reference_frame": "ICRS/BCRS",
            "type": "DEFINITIVE",
            "time": 61312.84305555555,
            "spatial_x": 150061102.86562315,
            "spatial_y": 14147888.946220288,
            "spatial_z": 5932681.390014724,
            "velocity_x": -3.581165141012013,
            "velocity_y": 27.12187286754729,
            "velocity_z": 11.780470235948881,
        },
    }


def small_frame():
    height, width = 18, 20
    scale = 0.11 / 3600
    transform = (
        (models.Shift(-9) & models.Shift(-8))
        | (models.Scale(-scale) & models.Scale(scale))
        | models.Pix2Sky_TAN()
        | models.RotateNative2Celestial(268.312, -29.327, 180)
    )
    wcs = WCS(
        forward_transform=transform,
        input_frame=Frame2D(name="detector"),
        output_frame=CelestialFrame(
            reference_frame=ICRS(), unit=(u.deg, u.deg), name="icrs"
        ),
    )
    wcs.bounding_box = ((-0.5, width - 0.5), (-0.5, height - 0.5))
    meta = timing_metadata()
    exposure = meta["exposure"]
    exposure.update(
        {
            "start_time": Time(exposure["start_time"]),
            "end_time": Time(exposure["end_time"]),
            "type": "WFI_IMAGE",
            "engineering_quality": "OK",
            "effective_exposure_time": 66.41188,
            "truncated": False,
            "hga_move": False,
            "data_problem": "?",
        }
    )
    steps = {
        k: "COMPLETE"
        for k in (
            "assign_wcs",
            "dark",
            "dq_init",
            "flat_field",
            "linearity",
            "photom",
            "ramp_fit",
            "refpix",
            "saturation",
            "tweakreg",
        )
    }
    meta.update(
        {
            "product_type": "l2",
            "model_type": "ImageModel",
            "telescope": "ROMAN",
            "coordinates": {"reference_frame": "ICRS"},
            "wcs": wcs,
            "instrument": {
                "detector": "WFI06",
                "name": "WFI",
                "optical_element": "F146",
            },
            "cal_step": {**steps, "flux": "INCOMPLETE"},
            "photometry": {"conversion_megajanskys": 0.1689871, "pixel_area": 2.63e-13},
            "ref_file": {"crds": {"context": "roman_0104.pmap"}},
            "observation": {"visit_id": "0105402002001002003"},
        }
    )
    shape = (height, width)
    return {
        "meta": meta,
        "data": np.arange(height * width, dtype=np.float32).reshape(shape),
        "err": np.full(shape, 0.05, dtype=np.float16),
        "dq": np.zeros(shape, dtype=np.uint32),
        "dq2": np.zeros(shape, dtype=np.uint32),
    }


class RomanTimingTests(unittest.TestCase):
    def test_source_dependent_bjd_checks_sign_epoch_units_and_scale(self):
        timing = ExposureTiming.from_metadata(timing_metadata())
        self.assertTrue(timing.has_barycentric_time)
        self.assertAlmostEqual(timing.mid_mjd_utc, 61312.843456302086, places=10)
        self.assertAlmostEqual(
            timing.provenance["ephemeris"]["propagation_s"], 34.6245, places=5
        )
        self.assertAlmostEqual(timing.provenance["elapsed_s"], 69.575, places=6)
        state = timing.provenance["ephemeris"]
        np.testing.assert_allclose(
            state["midpoint_position_km"],
            np.array(state["position_km"])
            + state["propagation_s"] * np.array(state["velocity_km_s"]),
            atol=1e-8,
            rtol=0,
        )
        midpoint = Time("2026-09-29T20:14:34.624500", scale="utc")
        position = (
            np.array([150061102.86562315, 14147888.946220288, 5932681.390014724]) * u.km
        )
        velocity = (
            np.array([-3.581165141012013, 27.12187286754729, 11.780470235948881])
            * u.km
            / u.s
        )
        ra = [0, 90, 180, 268.31]
        dec = [0, 0, 0, -29.275]
        directions = SkyCoord(ra, dec, unit=u.deg).cartesian.xyz
        projection = (position + 34.6245 * u.s * velocity) @ directions
        expected = (midpoint.tdb + TimeDelta(projection / (299792.458 * u.km / u.s))).jd
        result = timing.bjd_tdb(ra, dec)
        np.testing.assert_allclose(result, expected, rtol=0, atol=5e-10)
        self.assertGreater(result[0], midpoint.tdb.jd)
        self.assertLess(result[2], midpoint.tdb.jd)
        self.assertIsInstance(timing.bjd_tdb(ra[0], dec[0]), float)
        self.assertEqual(timing.bjd_tdb([[0], [180]], [0, 10]).shape, (2, 2))
        for bad in ((np.nan, 0), (360.01, 5), (0, -91), (30, np.inf)):
            with self.subTest(coords=bad), self.assertRaises(FrameError):
                timing.bjd_tdb(*bad)

    def test_no_silent_substitution_for_missing_or_implausible_trajectory(self):
        for patch in (
            None,
            {"time": 61312.85},
            {"time": 0},
            {"spatial_x": 150061102865.0},
            {"velocity_y": np.nan},
            {"velocity_z": None},
            {"type": "UNKNOWN"},
            {"ephemeris_reference_frame": "GCRS"},
        ):
            meta = timing_metadata()
            if patch is None:
                del meta["ephemeris"]
            else:
                meta["ephemeris"].update(patch)
            with self.subTest(patch=patch):
                timing = ExposureTiming.from_metadata(meta)
                self.assertFalse(timing.has_barycentric_time)
                self.assertIsNotNone(timing.provenance["bjd_unavailable_reason"])
                self.assertAlmostEqual(timing.mid_mjd_utc, 61312.843456302086)
                with self.assertRaisesRegex(FrameError, "BJD_TDB unavailable"):
                    timing.bjd_tdb(268, -29)
                json.dumps(timing.provenance, allow_nan=False)

    def test_predicted_state_is_identified_and_engineering_flags_are_honored(self):
        meta = timing_metadata()
        meta["ephemeris"]["type"] = "PREDICTED"
        timing = ExposureTiming.from_metadata(meta)
        self.assertTrue(timing.has_barycentric_time)
        self.assertIn("Predicted", " ".join(timing.provenance["warnings"]))
        meta["exposure"]["engineering_quality"] = "SUSPECT"
        self.assertFalse(ExposureTiming.from_metadata(meta).has_barycentric_time)

    def test_utc_validation_and_leap_second(self):
        for value in (
            None,
            61312,
            "nonsense",
            Time(61312, format="mjd", scale="tdb"),
            "2026-10-01T00:00:00",
        ):
            meta = timing_metadata()
            meta["exposure"]["start_time"] = value
            with self.subTest(value=value), self.assertRaises(FrameError):
                ExposureTiming.from_metadata(meta)
        leap = ExposureTiming.from_metadata(
            {
                "exposure": {
                    "start_time": "2016-12-31T23:59:59",
                    "end_time": "2017-01-01T00:00:00",
                }
            }
        )
        self.assertAlmostEqual(leap.provenance["elapsed_s"], 2)
        self.assertAlmostEqual(leap.mid_mjd_utc, Time("2016-12-31T23:59:60").mjd)


class RomanFrameTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "exposure.asdf"
        self.root = small_frame()

    def write(self, compression="lz4"):
        with asdf.AsdfFile({"roman": self.root}) as af:
            af.write_to(self.path, all_array_compression=compression)

    def test_compressed_arrays_quality_bits_and_detached_lifetime(self):
        self.root["data"][0, 0] = np.nan
        self.root["err"][0, 1:4] = [np.inf, 0, -1]
        self.root["dq"][1, :6] = [1, 2, 4, 5, 1025, 2**31]
        self.root["dq2"][2, 0] = 2**27
        self.write()
        with read_frame(self.path) as frame:
            self.assertEqual(
                (frame.detector, frame.filter, frame.unit), ("WFI06", "F146", "DN/s")
            )
            self.assertEqual(frame.exposure_s, 66.41188)
            self.assertEqual(frame.dq.dtype, np.uint32)
            self.assertEqual(frame.data.dtype, np.float32)
            self.assertEqual(frame.err.dtype, np.float32)
            self.assertEqual(frame.usable.dtype, np.bool_)
            self.assertEqual(
                frame.provenance["observation"]["visit_id"], "0105402002001002003"
            )
            self.assertEqual(frame.provenance["quality"]["dq_bits"]["DO_NOT_USE"], 3)
            self.assertEqual(frame.provenance["quality"]["dq2_nonzero"], 1)
            self.assertEqual(np.count_nonzero(~frame.usable), 11)
            self.assertIn("roman_0104", " ".join(frame.provenance["warnings"]))
            json.dumps(frame.provenance, allow_nan=False)
        frame.close()
        comparison = read_frame(self.path, allow_recovered_jumps=True)
        self.path.unlink()
        self.assertTrue(comparison.usable[1, 2])
        self.assertFalse(comparison.usable[1, 3])
        self.assertEqual(np.count_nonzero(~comparison.usable), 10)
        self.assertEqual(frame.data[2, 3], 43.0)
        self.assertEqual(replace(frame, data=frame.data + 1).data[2, 3], 44.0)
        self.assertTrue(np.isfinite(frame.bjd_tdb(*frame.pixel_to_world(3, 4))))

    def test_partial_ramps_only_relax_two_flags(self):
        self.root["dq"][0, :16] = np.arange(16, dtype=np.uint32)
        self.root["dq"][1, :4] = [2, 4, 6, 2]
        self.root["err"][1, 0] = 0
        self.root["err"][1, 1] = np.nan
        self.root["dq2"][1, 2] = 4
        self.root["data"][1, 3] = np.inf
        self.write()
        frame = read_frame(self.path, allow_partial_ramps=True)
        self.assertEqual(np.flatnonzero(frame.usable[0, :16]).tolist(), [0, 2, 4, 6])
        self.assertFalse(np.any(frame.usable[1, :4]))
        self.assertEqual(frame.provenance["quality"]["retained_flagged_pixels"], 3)
        self.assertIn("Partial ramp", " ".join(frame.provenance["warnings"]))
        with self.assertRaisesRegex(FrameError, "booleans"):
            read_frame(self.path, allow_partial_ramps="false")

    def test_uniform_rates_are_signed_differences_with_independent_quality(self):
        dumo = np.full_like(self.root["data"], 0.25, dtype=np.float16)
        dumo[0, :5] = [0, 2, -1.25, np.nan, np.inf]
        self.root["dumo"] = dumo
        self.root["data"][0, 5] = np.nan  # finite DUMO cannot rescue a failed ramp
        self.root["err"][0, 6] = 0
        self.root["dq"][1, :7] = [4, 2, 6, 5, 1, 16, 32]
        self.root["dq2"][1, 7] = 1
        self.write()
        optimal = read_frame(self.path)
        uniform = read_frame(self.path, use_uniform_ramps=True)
        recovered = read_frame(
            self.path, use_uniform_ramps=True, allow_recovered_jumps=True
        )
        self.assertEqual(optimal.data[0, 1], 1)
        self.assertTrue(optimal.usable[0, 3])  # DUMO not used
        self.assertFalse(optimal.provenance["ramp"]["error_is_proxy"])
        self.assertEqual(uniform.data.dtype, np.float32)
        self.assertEqual(uniform.unit, "DN/s")
        np.testing.assert_equal(uniform.data[0, :3], [0, 3, 0.75])
        np.testing.assert_equal(
            uniform.usable[0, :7], [True, True, True, False, False, False, False]
        )
        self.assertFalse(np.isfinite(uniform.data[0, 3:6]).any())
        self.assertFalse(uniform.usable[1, :8].any())
        self.assertEqual(np.flatnonzero(recovered.usable[1, :8]).tolist(), [0])
        self.assertEqual(recovered.data[1, 0], 20.25)
        np.testing.assert_equal(recovered.err, optimal.err)
        np.testing.assert_equal(recovered.dq, optimal.dq)
        self.assertEqual(recovered.mid_mjd_utc, optimal.mid_mjd_utc)
        self.assertTrue(recovered.provenance["ramp"]["error_is_proxy"])
        self.assertEqual(recovered.provenance["ramp"]["expression"], "data + dumo")
        quality = recovered.provenance["quality"]
        self.assertTrue(quality["use_uniform_ramps"])
        self.assertEqual(quality["dumo_nonfinite_pixels"], 2)
        self.assertEqual(quality["dumo_usable_zero_pixels"], 1)
        self.assertEqual(quality["invalid_data_or_error"], 4)
        warnings = " ".join(recovered.provenance["warnings"])
        self.assertIn("weighting proxy", warnings)
        self.assertIn("roman_0104", warnings)
        json.dumps(recovered.provenance, allow_nan=False)

    def test_uniform_rates_require_a_valid_plane_and_unambiguous_units(self):
        self.write()
        with self.assertRaisesRegex(FrameError, "dumo"):
            read_frame(self.path, use_uniform_ramps=True)
        with self.assertRaisesRegex(FrameError, "booleans"):
            read_frame(self.path, use_uniform_ramps="false")
        with self.assertRaisesRegex(FrameError, "saturated"):
            read_frame(self.path, use_uniform_ramps=True, allow_partial_ramps=True)
        shape = self.root["data"].shape
        for plane, error in (
            (np.zeros((8, 8), dtype=np.float16), "shape"),
            (np.zeros(shape, dtype=np.int16), "dtype"),
            (np.full(shape, np.nan, dtype=np.float16), "no usable"),
        ):
            with self.subTest(error=error):
                self.root["dumo"] = plane
                self.write()
                with self.assertRaisesRegex(FrameError, error):
                    read_frame(self.path, use_uniform_ramps=True)
        self.root["dumo"] = np.zeros(shape, dtype=np.float16)
        self.write()
        frame = read_frame(self.path, use_uniform_ramps=True)
        self.assertTrue(frame.usable.all())
        self.assertIn("corrections are zero", " ".join(frame.provenance["warnings"]))
        self.root["meta"]["cal_step"]["flux"] = "COMPLETE"
        self.write()
        with self.assertRaisesRegex(FrameError, "DN/s"):
            read_frame(self.path, use_uniform_ramps=True)

    def test_mast_identity_calibration_and_timing_are_verified(self):
        visit = "0105402002001002003"
        dataset = f"r{visit}_0001_wfi06_f146"
        filename = f"{dataset}_cal.asdf"
        self.root["meta"]["observation"]["program"] = 1054
        self.root["meta"].update(
            filename=filename, calibration_software_version="1.2.0"
        )
        self.write()
        product = Product(
            program=1054,
            visit_id=visit,
            dataset=dataset,
            detector="WFI06",
            band="F146",
            filename=filename,
            uri=f"mast:ROMAN/product/{filename}",
            size=self.path.stat().st_size,
            start_utc="2026-09-29T20:13:59.837000Z",
            end_utc="2026-09-29T20:15:09.412000Z",
            exposure_s=66.41188,
            ra=268.312,
            dec=-29.327,
            calibration="1.2.0",
            crds_context="roman_0104.pmap",
            filedate="2026-12-04T14:12:45.341000Z",
            archive_id="10993163",
            ephemeris=timing_metadata()["ephemeris"],
        )
        frame = read_frame(self.path)
        frame.validate_product(product)
        for patch in (
            {"size": product.size + 100},
            {"calibration": "1.3.0"},
            {"engineering_quality": "SUSPECT"},
            {"crds_context": "roman_0105.pmap"},
            {"exposure_s": 66.325},
            {"start_utc": "2026-09-29T20:14:00.123000Z"},
            {"ephemeris": {**product.ephemeris, "spatial_x": 150061120.00}},
        ):
            with self.subTest(patch=patch), self.assertRaises(FrameError):
                frame.validate_product(replace(product, **patch))

    def test_both_gwcs_directions_are_zero_based_and_vectorized(self):
        self.write()
        frame = read_frame(self.path)
        ra, dec = frame.pixel_to_world(9, 8)
        self.assertAlmostEqual(ra, 268.312, places=8)
        self.assertAlmostEqual(dec, -29.327, places=8)
        x, y = np.meshgrid([0, 10.1, 19], [0, 14.7, 17])
        xp, yp = frame.world_to_pixel(*frame.pixel_to_world(x, y))
        np.testing.assert_allclose(xp, x, atol=1e-7)
        np.testing.assert_allclose(yp, y, atol=1e-7)
        self.assertTrue(np.all(np.isnan(frame.world_to_pixel(20, 30))))
        self.assertEqual(len(frame.world_to_pixel([], [])[0]), 0)

    def test_flux_scaling_requires_correct_step_and_preserves_native_units(self):
        del self.root["dq2"]
        del self.root["meta"]["ephemeris"]
        self.root["meta"]["cal_step"]["flux"] = "COMPLETE"
        self.write()
        frame = read_frame(self.path)
        self.assertEqual(frame.unit, "MJy/sr")
        self.assertEqual(frame.data[0, 10], 10)
        self.assertIsNone(frame.provenance["quality"]["dq2_nonzero"])
        self.assertFalse(frame.has_barycentric_time)
        with self.assertRaises(FrameError):
            frame.bjd_tdb(0, 0)

    def test_rejects_wrong_product_calibration_and_unusable_frames(self):
        cases = (
            ("meta.product_type", "l1", "L2"),
            ("meta.instrument.detector", "WFI19", "detector"),
            ("meta.instrument.optical_element", "GRISM", "filter"),
            ("meta.exposure.truncated", True, "Truncated"),
            ("meta.exposure.truncated", None, "Truncated"),
            ("meta.exposure.engineering_quality", None, "engineering"),
            ("meta.exposure.data_problem", "LOST", "problem"),
            ("meta.exposure.effective_exposure_time", None, "effective exposure"),
            ("meta.exposure.effective_exposure_time", 85, "effective exposure"),
            ("meta.cal_step.ramp_fit", "SKIPPED", "ramp_fit"),
            ("meta.cal_step.flat_field", "FAILED", "flat_field"),
            ("meta.cal_step.flux", None, "flux"),
            ("meta.wcs", None, "GWCS"),
            ("data", np.zeros((2, 2, 3), dtype=np.float32), "shape"),
            ("err", np.zeros((10, 11), dtype=np.float16), "shape"),
            ("dq", np.zeros((18, 20), dtype=np.int32), "dtype"),
            ("dq", np.ones((18, 20), dtype=np.uint32), "no usable"),
        )
        for key, value, expected in cases:
            with self.subTest(key=key, expected=expected):
                self.root = small_frame()
                fields = key.split(".")
                node = self.root
                for field in fields[:-1]:
                    node = node[field]
                node[fields[-1]] = value
                self.write()
                with self.assertRaisesRegex(FrameError, expected):
                    read_frame(self.path)

    def test_wcs_matching_shape_and_scale_are_enforced(self):
        self.root["meta"]["wcs"].bounding_box = ((-0.5, 15.5), (-0.5, 17.5))
        self.write()
        with self.assertRaisesRegex(FrameError, "bounding box"):
            read_frame(self.path)
        self.root = small_frame()
        self.root["meta"]["wcs"].forward_transform[2].factor = -0.5 / 3600
        self.write()
        with self.assertRaisesRegex(FrameError, "plate scale"):
            read_frame(self.path)

    def test_corrupt_asdf_science_block_is_rejected(self):
        self.write(compression=None)
        raw = bytearray(self.path.read_bytes())
        offset = raw.index(self.root["data"].tobytes())
        raw[offset + 8] ^= 1
        self.path.write_bytes(raw)
        with self.assertRaises(FrameError):
            read_frame(self.path)
        self.path.write_bytes(b"not an ASDF file")
        with self.assertRaises(FrameError):
            read_frame(self.path)


@unittest.skipUnless(
    os.environ.get("ROMAN_TEST_WFI06_ASDF"),
    "Optional local Roman commissioning exposure",
)
class RomanCommissioningTests(unittest.TestCase):
    def test_wfi06_uniform_rate_from_archived_difference(self):
        path = Path(os.environ["ROMAN_TEST_WFI06_ASDF"])
        frame = read_frame(path, use_uniform_ramps=True, allow_recovered_jumps=True)
        # Archived optimal rate and signed DUMO at a DQ=0 test pixel.
        expected = np.float32(71.88331604003906 - 0.58251953125)
        self.assertEqual(frame.data[2044, 2044], expected)
        self.assertTrue(frame.usable[2044, 2044])
        self.assertEqual(frame.provenance["quality"]["usable_pixels"], 15462960)
        self.assertEqual(frame.provenance["quality"]["dumo_dtype"], "float16")
        self.assertTrue(frame.provenance["ramp"]["error_is_proxy"])
        self.assertEqual(frame.unit, "DN/s")

    def test_wfi06_f146_calibrated_archive_product(self):
        path = Path(os.environ["ROMAN_TEST_WFI06_ASDF"])
        frame = read_frame(path)
        self.assertEqual(
            frame.provenance["filename"],
            "r0105402002001002003_0001_wfi06_f146_cal.asdf",
        )
        self.assertEqual(frame.data.shape, (4088, 4088))
        self.assertEqual(frame.provenance["quality"]["usable_pixels"], 13616667)
        self.assertAlmostEqual(
            frame.bjd_tdb(*frame.pixel_to_world(2044, 2044)), 2461313.34351979, places=7
        )
        x, y = np.meshgrid(np.linspace(0, 4087, 100), np.linspace(0, 4087, 100))
        xp, yp = frame.world_to_pixel(*frame.pixel_to_world(x, y))
        self.assertLess(np.max(np.hypot(xp - x, yp - y)), 1e-6)
        catalog = path.with_name(path.name.replace("_cal.asdf", "_cat.parquet"))
        if catalog.is_file():
            import pyarrow.parquet as pq

            fields = ["ra_psf", "dec_psf", "x_psf", "y_psf"]
            table = pq.read_table(catalog, columns=fields)
            ra, dec, x, y = (table[name].to_numpy() for name in fields)
            finite = np.isfinite(ra + dec + x + y)
            self.assertEqual(np.count_nonzero(finite), 26360)
            xp, yp = frame.world_to_pixel(ra[finite], dec[finite])
            self.assertLess(np.max(np.hypot(xp - x[finite], yp - y[finite])), 1e-6)


@unittest.skipUnless(
    os.environ.get("ROMAN_TEST_TERRY_PARQUET"), "Optional local Terry catalog"
)
class RomanRosterTests(unittest.TestCase):
    def test_terry_projection_reproduces_included_roster(self):
        root = Path(__file__).resolve().parents[3]
        script = runpy.run_path(str(root / "scripts" / "benchmark-roman-roster.py"))
        included = (
            root
            / "services"
            / "worker"
            / "app"
            / "roman"
            / "data"
            / "rehearsal_sources.csv"
        )
        with TemporaryDirectory() as directory:
            output = Path(directory) / "sources.csv"
            result = script["build_roster"](
                Path(os.environ["ROMAN_TEST_TERRY_PARQUET"]), output
            )
            self.assertEqual(result["eligible"], 4817)
            self.assertEqual(result["selected"], 1000)
            self.assertEqual(output.read_bytes(), included.read_bytes())
            sample = np.genfromtxt(output, names=True, delimiter=",")
            self.assertTrue(np.all(np.diff(sample["F146_zero_based_file_index"]) > 0))
            bins = np.histogram(sample["F146_AB"], bins=result["ab_bin_edges"])[0]
            self.assertEqual(bins.tolist(), [100] * 10)


if __name__ == "__main__":
    unittest.main()
