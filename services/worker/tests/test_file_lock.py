import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest

from app.file_lock import exclusive_file_lock


class FileLockTests(unittest.TestCase):
    def test_another_process_waits_and_can_acquire_after_the_owner_exits(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "prepare.lock"
            started, acquired = Event(), Event()

            def contender():
                started.set()
                with exclusive_file_lock(path):
                    acquired.set()

            code = "from app.file_lock import exclusive_file_lock; import sys\nwith exclusive_file_lock(sys.argv[1]):\n print('locked', flush=True)\n input()\n"
            environment = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
            with subprocess.Popen([sys.executable, "-c", code, str(path)], env=environment,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as owner:
                thread = Thread(target=contender, daemon=True)
                try:
                    self.assertEqual(owner.stdout.readline().strip(), "locked")
                    thread.start()
                    self.assertTrue(started.wait(5))
                    self.assertFalse(acquired.wait(.15), "Both processes acquired the same calibration lock")
                finally:
                    output, error = owner.communicate("\n", timeout=10)
                self.assertEqual(owner.returncode, 0, error)
                self.assertTrue(acquired.wait(5))
                thread.join(timeout=5)
            with self.assertRaisesRegex(ValueError, "fixture"):
                with exclusive_file_lock(path):
                    raise ValueError("fixture")
            with exclusive_file_lock(path):
                self.assertTrue(path.exists(), "Release must preserve the shared lock file")
