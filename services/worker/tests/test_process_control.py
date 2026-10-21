import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from app.process_control import process_options, stop_process


class ProcessControlTests(unittest.TestCase):
    def test_native_process_can_be_cancelled(self):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                   stdin=subprocess.DEVNULL, **process_options())
        try:
            stop_process(process, grace_seconds=.1)
            self.assertIsNotNone(process.poll())
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()

    def test_windows_cancellation_targets_the_entire_tree(self):
        process = Mock(pid=123, poll=Mock(return_value=None))
        with patch("app.process_control.os.name", "nt"), patch.object(subprocess, "CREATE_NEW_PROCESS_GROUP", 512, create=True), patch("app.process_control.subprocess.run") as run:
            self.assertEqual(process_options(), {"creationflags": 512})
            stop_process(process)
        self.assertEqual(run.call_args.args[0], ["taskkill", "/PID", "123", "/T", "/F"])
        process.wait.assert_called_once()


if __name__ == "__main__":
    unittest.main()
