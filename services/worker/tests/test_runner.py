import tempfile
import json
import zipfile
import unittest
import os
import signal
import subprocess
import sys
from PIL import Image
from threading import Event, Timer
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.runner import ExoticRunError, _artifacts, _remove_corrupt_reference_files, _safe_child, _validate_exotic_output, _create_submission_package, quality_from_output, reduction_timeout, run_reduction, stop_process, wait_for_process
from app.models import ObservationMetadata, ReductionRequest
from app.executions import ReductionCancelled


class ValidateExoticOutputTests(unittest.TestCase):
    def test_run_forwards_preparation_counts_before_launching_exotic(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            updates = []
            metadata = ObservationMetadata(target="WASP-39 b", telescope="LCO", observed_at="2024-06-06",
                                           frame_count=80, initialization_path=f"{directory}/job/inits.json")
            def inspect(request, *, cancelled, inspection_progress):
                for completed in [0, 20, 80]:
                    inspection_progress(1., f"Preparing EXOTIC images {completed} of 80")
                return metadata
            result = object()
            with patch("app.exotic_reduction.prepare", side_effect=inspect), \
                 patch("app.runner.run_initialized", return_value=result) as run:
                self.assertIs(run_reduction(ReductionRequest(job_id="fixture-job", archive_path="fixture-job/input.zip"),
                    lambda *args: updates.append(args)), result)
            for completed in [0, 20, 80]:
                self.assertIn((19, f"Preparing EXOTIC images {completed} of 80", None), updates)
            run.assert_called_once()

    def test_work_paths_accept_relative_and_symlinked_roots_without_allowing_escape(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "work"
            root.mkdir()
            linked = Path(directory) / "linked"
            linked.symlink_to(root, target_is_directory=True)
            (root / "escape").symlink_to(Path(directory), target_is_directory=True)
            for work_root in (Path(os.path.relpath(root)), linked):
                with self.subTest(root=work_root):
                    self.assertEqual(_safe_child(work_root, "job"), root.resolve() / "job")
                    for relative in ("..", "../other", "escape/other", str(Path(directory).resolve() / "other")):
                        with self.assertRaisesRegex(ExoticRunError, "outside the configured root"):
                            _safe_child(work_root, relative)

    def test_corrupt_reference_cleanup_uses_the_configured_model_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "models"
            cache.mkdir()
            corrupt = cache / "corrupt.fits"
            corrupt.write_bytes(b"")
            home = Path(directory) / "home"
            default = home / ".ldtk" / "other.fits"
            default.parent.mkdir(parents=True)
            default.write_bytes(b"")
            with patch.dict(os.environ, {"LDTK_ROOT": str(cache)}), patch("app.runner.Path.home", return_value=home):
                self.assertEqual(_remove_corrupt_reference_files(), 1)
            self.assertFalse(corrupt.exists())
            self.assertTrue(default.exists())

    def test_large_night_can_run_past_two_hours_but_remains_bounded(self):
        with patch.dict(os.environ):
            os.environ.pop("EXOPLANET_WORLD_JOB_TIMEOUT", None)
            os.environ.pop("EXORELAY_JOB_TIMEOUT", None)
            self.assertGreater(reduction_timeout(566), 2 * 3600)
            self.assertGreater(reduction_timeout(566), reduction_timeout(80))
            self.assertGreaterEqual(reduction_timeout(1689), 1800 + 30 * 1689)
            self.assertEqual(reduction_timeout(100000), reduction_timeout(10000))
            self.assertEqual(reduction_timeout(566, refit=True), 2 * 3600)
        with patch.dict(os.environ, {"EXORELAY_JOB_TIMEOUT": "1234"}):
            self.assertEqual(reduction_timeout(566), 1234)
            self.assertEqual(reduction_timeout(566, refit=True), 1234)
        with patch.dict(os.environ, {"EXOPLANET_WORLD_JOB_TIMEOUT": "4567", "EXORELAY_JOB_TIMEOUT": "1234"}):
            self.assertEqual(reduction_timeout(1689), 4567)

    def test_explicit_exception_summary_preserves_corrupt_reference_retry(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            root = Path(directory) / "corrupt-reference"
            root.mkdir()
            metadata = ObservationMetadata(target="WASP-39 b", telescope="LCO", observed_at="2024-06-06",
                                           frame_count=3, initialization_path=str(root / "inits.json"))
            messages = iter(["EXOTIC reduction failed: OSError: Empty or corrupt FITS file", "EXOTIC reduction failed: ValueError: second attempt"])
            def start(args, **kwargs):
                kwargs["stdout"].write(next(messages) + "\n")
                return unittest.mock.MagicMock()
            with patch("app.exotic_reduction.prepare", return_value=metadata), \
                 patch("app.runner.subprocess.Popen", side_effect=start) as process, \
                 patch("app.runner.wait_for_process", return_value=1), \
                 patch("app.runner._remove_corrupt_reference_files", return_value=1) as clear:
                with self.assertRaisesRegex(ExoticRunError, "second attempt"):
                    run_reduction(ReductionRequest(job_id=root.name, archive_path=f"{root.name}/input.zip"), lambda *args: None)
            clear.assert_called_once()
            self.assertEqual(process.call_count, 2)

    def test_actual_fitting_exception_is_shown_instead_of_trailing_debug_messages(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            root = Path(directory) / "fitting-failure"
            root.mkdir()
            metadata = ObservationMetadata(target="WASP-39 b", telescope="LCO", observed_at="2024-06-06",
                                           frame_count=566, initialization_path=str(root / "inits.json"))
            message = "EXOTIC reduction failed: ValueError: Residuals are not finite in the initial point."
            def start(args, **kwargs):
                kwargs["stdout"].write(message + "\n" + "DEBUG: low flux warning\n" * 12)
                return unittest.mock.MagicMock()
            with patch("app.exotic_reduction.prepare", return_value=metadata), \
                 patch("app.runner.subprocess.Popen", side_effect=start), patch("app.runner.wait_for_process", return_value=1):
                with self.assertRaises(ExoticRunError) as raised:
                    run_reduction(ReductionRequest(job_id=root.name, archive_path=f"{root.name}/input.zip"), lambda *args: None)
            self.assertEqual(str(raised.exception), message)

    def test_catalog_outage_is_reported_cleanly_and_native_cli_flags_are_preserved(self):
        for archive, mode, catalog_mode in [("input.zip", "-red", "-nea"), ("input.txt", "-pre", "-ov")]:
            with self.subTest(archive=archive), tempfile.TemporaryDirectory() as directory, \
                    patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
                root = Path(directory) / "fixture-job"
                root.mkdir()
                metadata = ObservationMetadata(target="TrES-5 b", telescope="Cecilia", observed_at="2014-07-09",
                                               frame_count=3, initialization_path=str(root / "inits.json"))
                message = "NASA catalog lookup failed: NASA's catalog database is temporarily unavailable. Retry later."
                def start(args, **kwargs):
                    kwargs["stdout"].write(message + "\n")
                    return unittest.mock.MagicMock()
                with patch("app.exotic_reduction.prepare", return_value=metadata), \
                        patch("app.runner.subprocess.Popen", side_effect=start) as process, \
                        patch("app.runner.wait_for_process", return_value=1):
                    with self.assertRaises(ExoticRunError) as raised:
                        run_reduction(ReductionRequest(job_id="fixture-job", archive_path=f"fixture-job/{archive}"), lambda *args: None)
                self.assertEqual(str(raised.exception), message)
                args = process.call_args.args[0]
                self.assertEqual(args[0], sys.executable)
                self.assertEqual(Path(args[1]).name, "exotic_process.py")
                self.assertTrue(Path(args[1]).is_file())
                self.assertEqual(args[2:], [mode, str(root / "inits.json"), catalog_mode])
                self.assertEqual(process.call_args.kwargs["cwd"], root.resolve())
                self.assertTrue(process.call_args.kwargs["start_new_session"])

    def test_target_result_not_comparison_diagnostics_is_packaged_and_displayed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "output"
            diagnostic = output / "Diagnostics" / "comp1"
            diagnostic.mkdir(parents=True)
            for folder, content in [(output, b"target"), (diagnostic, b"comparison")]:
                (folder / "AAVSO_target.txt").write_bytes(content)
                (folder / "FinalLightCurve_target.png").write_bytes(content)
            (root / "preview-calibration").mkdir()
            (root / "preview-calibration" / "reference.fits").write_bytes(b"private")
            (root / "reference-wcs.fits").write_bytes(b"private")
            (root / "planet-identity.json").write_bytes(b"private")
            (root / "nasa-parameters.json").write_bytes(b"private")
            (root / "plate-solve-fixture.json").write_bytes(b"private")
            (root / "plate-solve-fixture.fits").write_bytes(b"private")
            (root / "frame-preparation.json").write_bytes(b"private")
            (root / "frame-preparation.tmp").write_bytes(b"private")
            _create_submission_package(output)
            with zipfile.ZipFile(root / "submission.zip") as package:
                self.assertEqual(package.read("AAVSO_target.txt"), b"target")
                self.assertEqual(package.read("FinalLightCurve_target.png"), b"target")
            self.assertFalse(any(artifact.path == "planet-identity.json" for artifact in _artifacts(root)))
            self.assertFalse(any(artifact.path == "nasa-parameters.json" for artifact in _artifacts(root)))
            plots = [artifact.path for artifact in _artifacts(root) if artifact.kind == "plot"]
            self.assertEqual(plots, ["output/FinalLightCurve_target.png"])
            self.assertFalse(any("reference" in artifact.path or "plate-solve" in artifact.path or "frame-preparation" in artifact.path for artifact in _artifacts(root)))

    def test_package_write_failure_preserves_the_existing_download(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "output"
            output.mkdir()
            (output / "AAVSO_target.txt").write_bytes(b"report")
            (output / "FinalLightCurve_target.png").write_bytes(b"plot")
            package = root / "submission.zip"
            package.write_bytes(b"existing download")
            with patch("app.runner.zipfile.ZipFile.write", side_effect=OSError("Disk write failed")):
                with self.assertRaises(OSError):
                    _create_submission_package(output)
            self.assertEqual(package.read_bytes(), b"existing download")
            self.assertFalse((root / "submission.zip.partial").exists())

    def test_missing_target_result_cannot_be_replaced_by_a_comparison_fit(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            diagnostic = output / "Diagnostics" / "comp1"
            diagnostic.mkdir(parents=True)
            (diagnostic / "AAVSO_comp.txt").write_text("comparison")
            (diagnostic / "FinalLightCurve_comp.png").write_bytes(b"comparison")
            with self.assertRaises(ExoticRunError):
                _validate_exotic_output(output)

    def test_quality_accepts_native_paths_and_scientific_notation(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "working_artifacts").mkdir()
            values = {"Transit depth (Rp/Rs)^2": "2.5e-1 ± 1e-2 %",
                      "Ratio of Planet to Stellar Radius (Rp/R*)": ".05 +/- .001",
                      "Scatter in the residuals": "1.2e-1 %"}
            (output / "working_artifacts" / "FinalParams_target.json").write_text(json.dumps({"FINAL PLANETARY PARAMETERS": values}))
            metrics = quality_from_output(output)
            self.assertEqual(metrics.transit_depth_percent, .25)
            self.assertEqual(metrics.radius_ratio, .05)
            self.assertEqual(metrics.residual_scatter_percent, .12)

    def test_failed_retry_cannot_reuse_a_previous_report_and_plot(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"EXORELAY_WORK_ROOT": directory}):
            root = Path(directory) / "retry-job"
            output = root / "output"
            output.mkdir(parents=True)
            (output / "AAVSO_old.txt").write_text("old results")
            (output / "FinalLightCurve_old.png").write_bytes(b"old plot")
            def inspect(*args, **kwargs):
                output.mkdir()
                return ObservationMetadata(target="CoRoT-2 b", telescope="Cecilia", observed_at="2019-08-23", frame_count=3, initialization_path=str(root / "inits.json"))
            request = ReductionRequest(job_id="retry-job", archive_path="retry-job/input.zip")
            with patch("app.exotic_reduction.prepare", side_effect=inspect), patch("app.runner.subprocess.Popen"), patch("app.runner.wait_for_process", return_value=0):
                with self.assertRaisesRegex(ExoticRunError, "complete report"):
                    run_reduction(request, lambda *args: None)
            self.assertTrue(list((root / "previous-attempts").rglob("AAVSO_old.txt")))
            self.assertFalse(any(artifact.kind in {"report", "plot"} for artifact in _artifacts(root)))

    def test_nonfinite_optional_quality_values_do_not_break_result_serialization(self):
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)
            (output/'FinalParams_test.json').write_text(json.dumps({'FINAL PLANETARY PARAMETERS':{
                'Transit depth (Rp/Rs)^2':'1e309 +/- 0.1',
                'Scatter in the residuals':'1e309 %',
                'Ratio of Planet to Stellar Radius (Rp/R*)':'.1 +/- .01'}}))
            metrics=quality_from_output(output)
            self.assertIsNone(metrics.transit_depth_percent)
            self.assertIsNone(metrics.residual_scatter_percent)
            self.assertEqual(metrics.radius_ratio,.1)

    def test_cancelling_an_actual_child_process_terminates_it(self):
        cancelled = Event()
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        timer = Timer(0.1, cancelled.set)
        timer.start()
        try:
            with self.assertRaises(ReductionCancelled):
                wait_for_process(process, 60, cancelled)
            self.assertIsNotNone(process.poll())
        finally:
            timer.cancel()
            stop_process(process)

    def test_timeout_also_terminates_the_child_process(self):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        try:
            with self.assertRaises(subprocess.TimeoutExpired):
                wait_for_process(process, 0.05)
            self.assertIsNotNone(process.poll())
        finally:
            stop_process(process)

    def test_also_kills_a_descendant_that_ignores_termination(self):
        child = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready',flush=True); time.sleep(60)"
        parent = f"import subprocess,sys,time; child=subprocess.Popen([sys.executable,'-c',{child!r}],stdout=subprocess.PIPE,text=True); child.stdout.readline(); print(child.pid,flush=True); time.sleep(60)"
        process = subprocess.Popen([sys.executable, "-c", parent], stdout=subprocess.PIPE, text=True, start_new_session=True)
        try:
            self.assertTrue(process.stdout.readline().strip().isdigit())
            with patch("app.runner.os.killpg", wraps=os.killpg) as kill_group:
                stop_process(process)
            self.assertIsNotNone(process.poll())
            kill_group.assert_any_call(process.pid, signal.SIGTERM)
            kill_group.assert_any_call(process.pid, signal.SIGKILL)
        finally:
            stop_process(process)
            process.stdout.close()

    def test_accepts_complete_exotic_output_without_wrapper_science_vetoes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "AAVSO_test.txt").write_text(
                "#TYPE=EXOPLANET\n#DATE_TYPE=BJD_TDB\n#MEASUREMENT_TYPE=Rnflux\n"
                "#PRIORS=Rp/R*=0.1\n#RESULTS=Rp/R*=0.8 +/- 0.01\n"
                "2450000.0,1.0,0.01,1.2,0\n2450000.1,0.8,0.01,1.1,0\n",
                encoding="utf-8",
            )
            Image.new("RGB", (2, 2)).save(output / "FinalLightCurve_test.png")
            _validate_exotic_output(output)

    def test_truncated_plots_and_invalid_measurements_are_not_reported_as_success(self):
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)
            report=output/'AAVSO_test.txt'
            plot=output/'FinalLightCurve_test.png'
            headers='#TYPE=EXOPLANET\n#DATE_TYPE=BJD_TDB\n#MEASUREMENT_TYPE=Rnflux\n'
            report.write_text(headers+'2450000,1,.01,1\n2450001,1,.01,1\n')
            plot.write_bytes(b'partial PNG')
            with self.assertRaisesRegex(ExoticRunError,'incomplete output'):
                _validate_exotic_output(output)
            Image.new('RGB',(2,2)).save(plot)
            for body in ['', '2450000,nan,.01,1\n2450001,1,.01,1\n',
                         '2450000,1,0,1\n2450001,1,.01,1\n', '2450000,1,.01,1\n2450000,1,.01,1\n']:
                report.write_text(headers+body)
                with self.subTest(body=body),self.assertRaisesRegex(ExoticRunError,'incomplete output'):
                    _validate_exotic_output(output)

    def test_requires_the_files_exotic_promises_to_produce(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ExoticRunError):
                _validate_exotic_output(Path(directory))

    def test_removes_only_corrupt_ldtk_fits_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            valid = cache / "valid.fits"
            corrupt = cache / "corrupt.fits"
            fits.writeto(valid, np.ones((3, 3), dtype=np.float32))
            corrupt.write_bytes(b"")

            removed = _remove_corrupt_reference_files(cache)

            self.assertEqual(removed, 1)
            self.assertTrue(valid.exists())
            self.assertFalse(corrupt.exists())


if __name__ == "__main__":
    unittest.main()


class TransitOutsideFramesTests(unittest.TestCase):
    def test_a_fit_that_fails_after_exotic_finds_no_transit_in_the_frames_explains_why(self):
        from app.runner import exotic_failure_message
        sampler = "EXOTIC reduction failed: ValueError: Buffer has wrong number of dimensions (expected 2, got 0)"
        outside = ("Error: Estimated mid-transit not in observation range (check priors or observation time)\n"
                   "start:2460899.6288\n  end:2460899.678\nprior:2460854.8944\n")
        message = exotic_failure_message(outside + "Fitting a Light Curve Model to Your Data\n" + sampler + "\n")
        self.assertTrue(message.startswith("EXOTIC reduction failed: EXOTIC's predicted mid-transit is outside these frames"))
        self.assertLessEqual(len(message.removeprefix("EXOTIC reduction failed: ")), 200)
        # Without EXOTIC's report, and for catalog failures, the original cause stays.
        self.assertEqual(exotic_failure_message(sampler + "\n"), sampler)
        catalog = "NASA catalog lookup failed: NASA timed out."
        self.assertEqual(exotic_failure_message(outside + catalog + "\n"), catalog)
        self.assertIsNone(exotic_failure_message(outside))


class TransitOutsideQualityTests(unittest.TestCase):
    def test_a_completed_fit_records_that_exotic_found_no_transit_midpoint_in_the_frames(self):
        from pathlib import Path
        from app.runner import quality_from_output
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / "output"
            output.mkdir()
            self.assertFalse(quality_from_output(output).transit_outside_frames)
            (Path(root) / "exotic.log").write_text("Error: Estimated mid-transit not in observation range (check priors or observation time)\nEXOTIC has successfully run!!!\n")
            self.assertTrue(quality_from_output(output).transit_outside_frames)
            (Path(root) / "exotic.log").write_text("EXOTIC has successfully run!!!\n")
            self.assertFalse(quality_from_output(output).transit_outside_frames)


class PriorLimitTests(unittest.TestCase):
    @staticmethod
    def report(output: Path, priors: dict, results: dict) -> None:
        # EXOTIC writes these records as JSON with string values, rounded to their uncertainties.
        def record(values):
            return json.dumps({name: {"value": str(value), "uncertainty": None if spread is None else str(spread)}
                               for name, (value, spread) in values.items()})
        (output / "AAVSO_target.txt").write_text("#TYPE=EXOPLANET\n"
                                                 f"#PRIORS-XC={record(priors)}\n#RESULTS-XC={record(results)}\n"
                                                 "# EXOTIC is developed by Exoplanet Watch\n2461155.89,0.998,0.005,1.2\n")

    def test_values_cut_off_by_exotic_bounds_are_recorded_with_the_bound(self):
        from app.runner import prior_limits
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "output"
            output.mkdir()
            (root / "inits.json").write_text(json.dumps({"planetary_parameters": {}}))
            (root / "eaConf.json").write_text(json.dumps([{
                "pl_orbper": 50.0, "pl_orbpererr1": 0.0001, "pl_orbpererr2": -0.0001,
                "pl_tranmid": 2461000.0, "pl_tranmiderr1": 0.001, "pl_tranmiderr2": -0.001,
                "pl_ratdor": 60.0, "pl_orbincl": 84.0, "pl_ratror": 0.0812}]))
            self.assertEqual(quality_from_output(output).prior_limits, [])
            # Shaped like TOI-4600 b's egress-only fit: Rp/Rs within 1 sigma of 1.25 x the prior.
            priors = {"Rp/R*": (0.0808, 0.0011), "inc": (89.2, 0.3)}
            self.report(output, priors, {"Tc": (2461150.0, 0.038), "Rp/R*": (0.0984, 0.0076), "inc": (89.55, 0.14)})
            [limit] = quality_from_output(output).prior_limits
            self.assertEqual(limit.parameter, "rprs")
            self.assertAlmostEqual(limit.limit, 0.101)
            # 90 degrees is geometry, not a prior bound; a well-measured Rp/Rs stays clear of its cap.
            self.report(output, priors, {"Tc": (2461150.0, 0.0012), "Rp/R*": (0.081, 0.002), "inc": (89.99, 0.05)})
            self.assertEqual(prior_limits(output), [])
            # Mid-transit time: 35 sigma around the propagated ephemeris (epoch 3: 2461150 +- 0.0455).
            self.report(output, priors, {"Tc": (2461150.04, 0.01), "Rp/R*": (0.081, 0.002), "inc": (89.5, 0.1)})
            [limit] = prior_limits(output)
            self.assertEqual(limit.parameter, "tmid")
            self.assertAlmostEqual(limit.limit, 2461150.0455, places=6)
            # Below 90 degrees, prior + 5 is a bound; without a reported uncertainty the
            # rounded report prior is not used, and the saved selection is.
            self.report(output, {"Rp/R*": (0.1, None), "inc": (84.0, None)},
                        {"Tc": (2461150.0, 0.0012), "Rp/R*": (0.0, 0.0105), "inc": (88.95, 0.1)})
            limits = [(item.parameter, round(item.limit, 4)) for item in prior_limits(output)]
            self.assertEqual(limits, [("rprs", 0.0), ("inc", 89.0)])


class PartialTransitTests(unittest.TestCase):
    def test_frames_holding_part_of_the_predicted_transit_are_not_called_a_miss(self):
        import json
        from pathlib import Path
        from app.runner import exotic_failure_message, quality_from_output, transit_missed_frames
        # Qatar-1 b: EXOTIC's prior midpoint 6 minutes before the first frame; a 1.65-hour transit.
        log = ("Error: Estimated mid-transit not in observation range (check priors or observation time)\n"
               "start:2461326.315500769\n  end:2461326.3513590773\nprior:2461326.310778416\n")
        sampler = "EXOTIC reduction failed: ValueError: Buffer has wrong number of dimensions (expected 2, got 0)"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "inits.json").write_text(json.dumps({"planetary_parameters": {}}))
            (root / "eaConf.json").write_text(json.dumps([{"pl_orbper": 1.42002504, "pl_ratdor": 6.25, "pl_orbincl": 84.03, "pl_ratror": 0.1463}]))
            self.assertFalse(transit_missed_frames(log, root))
            self.assertEqual(exotic_failure_message(log + sampler + "\n", root), sampler)
            (root / "output").mkdir()
            (root / "exotic.log").write_text(log + "EXOTIC has successfully run!!!\n")
            self.assertFalse(quality_from_output(root / "output").transit_outside_frames)
            # The same frames a day later hold no part of that transit.
            missed = log.replace("start:2461326.3155", "start:2461327.3155").replace("end:2461326.3513", "end:2461327.3513")
            self.assertTrue(transit_missed_frames(missed, root))
            # The observer's own parameters are what EXOTIC fits with when supplied.
            (root / "inits.json").write_text(json.dumps({"exoplanet_world_parameter_source": "observer", "planetary_parameters": {
                "Orbital Period (days)": 1.42002504, "Ratio of Distance to Stellar Radius (a/Rs)": 6.25,
                "Orbital Inclination (deg)": 84.03, "Ratio of Planet to Stellar Radius (Rp/Rs)": 0.1463}}))
            (root / "eaConf.json").unlink()
            self.assertFalse(transit_missed_frames(log, root))
            # Without parameters to bound the transit, EXOTIC's report stands.
            (root / "inits.json").write_text("{}")
            self.assertTrue(transit_missed_frames(log, root))
