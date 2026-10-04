import tempfile
import unittest
import os
import signal
import subprocess
import sys
from threading import Event, Timer
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits

from app.runner import ExoticRunError, _remove_corrupt_reference_files, _validate_exotic_output, stop_process, wait_for_process
from app.executions import ReductionCancelled


class ValidateExoticOutputTests(unittest.TestCase):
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
                "#PRIORS=Rp/R*=0.1\n#RESULTS=Rp/R*=0.8 +/- 0.01\n",
                encoding="utf-8",
            )
            (output / "FinalLightCurve_test.png").write_bytes(b"plot")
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
