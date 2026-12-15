import ast
import importlib.util
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from astropy.io import fits

from app.exotic_startup import registration_frames, report, startup_progress


class StartupProgressTests(unittest.TestCase):
    def test_registration_counts_only_fully_processed_frames(self):
        with redirect_stdout(io.StringIO()) as output:
            frames = registration_frames(["a", "b"])
            self.assertEqual(next(frames), (0, "a"))
            self.assertIn("Registered 0 of 2 frames", output.getvalue())
            self.assertEqual(next(frames), (1, "b"))
            self.assertIn("Registered 1 of 2 frames", output.getvalue())
            self.assertNotIn("Registered 2", output.getvalue())
            frames.close()  # aborting mid-frame cannot complete it
            self.assertNotIn("Registered 2", output.getvalue())
            self.assertEqual(list(registration_frames(["a"])), [(0, "a")])
            self.assertIn("Registered 1 of 1 frames", output.getvalue())

    def test_terminal_progress_uses_current_project_name(self):
        output = io.StringIO()
        with redirect_stdout(output):
            report(20, "Loading EXOTIC")
        self.assertEqual(output.getvalue(), "EXOPLANET_WORLD_STAGE: 20\tLoading EXOTIC\n")

    def test_native_fits_checks_keep_valid_members_order_errors_and_timing_values(self):
        source = Path(importlib.util.find_spec("exotic.exotic").origin)
        function = next(n for n in ast.parse(source.read_text()).body
                        if isinstance(n, ast.FunctionDef) and n.name == "corruption_check")
        status = SimpleNamespace(setCurrentFilename=Mock(), fitsFormatError=Mock())
        namespace = dict(fits=fits, plateStatus=status, log_info=Mock(),
                         log=SimpleNamespace(debug=Mock()), sleep=Mock())
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"), namespace)
        namespace.update(get_ld_values=Mock(return_value=(1, 2, 3)),
                         img_time_bjd_tdb=Mock(side_effect=lambda header: header["TIME"]))
        originals = {k: namespace[k] for k in ["get_ld_values", "corruption_check", "img_time_bjd_tdb"]}
        with tempfile.TemporaryDirectory() as directory:
            files = []
            for index in range(3):
                path = Path(directory) / f"{index}.fits"
                fits.writeto(path, np.ones((8, 9)) + index)
                files.append(str(path))
            corrupt = Path(directory) / "broken.fits"
            corrupt.write_bytes(b"broken")
            files.insert(1, str(corrupt))
            expected = originals["corruption_check"](files)
            expected_calls = status.setCurrentFilename.call_args_list.copy()
            status.setCurrentFilename.reset_mock()
            output = io.StringIO()
            with redirect_stdout(output), startup_progress(namespace):
                self.assertEqual(namespace["get_ld_values"](), (1, 2, 3))
                actual = namespace["corruption_check"](files)
                self.assertEqual(actual, expected)
                self.assertEqual(status.setCurrentFilename.call_args_list, expected_calls)
                for timestamp in [1., 2., 3., 4.]:
                    self.assertEqual(namespace["img_time_bjd_tdb"]({"TIME": timestamp}), timestamp)
            self.assertIn("Checking EXOTIC FITS 0 of 4", output.getvalue())
            self.assertIn("Checking EXOTIC FITS 4 of 4", output.getvalue())
            self.assertIn("Reading EXOTIC timestamps 3 of 3", output.getvalue())
            self.assertNotIn("Reading EXOTIC timestamps 4 of 3", output.getvalue())
            self.assertIn("Calculating limb darkening", output.getvalue())
            for name, original in originals.items():
                self.assertIs(namespace[name], original)

    def test_failing_scientific_calls_keep_their_exception_and_restore_functions(self):
        original = Mock(side_effect=ValueError("original failure"))
        namespace = {"get_ld_values": original}
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "original failure"):
            with startup_progress(namespace):
                namespace["get_ld_values"]()
        self.assertIs(namespace["get_ld_values"], original)


if __name__ == "__main__":
    unittest.main()
