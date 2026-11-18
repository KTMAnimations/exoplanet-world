import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from services.browser_runner import browser_support as support


class BrowserStartupTests(TestCase):
    def test_progress_follows_completed_operations_without_changing_setup_order(self):
        events = []
        with patch.dict(os.environ), patch.object(Path, "mkdir"), patch.object(support, "install_transport"), \
             patch.object(support, "install_serial_runtime", side_effect=lambda **_: events.append("serial")), \
             patch.object(support, "install_phoenix_transport", side_effect=lambda: events.append("phoenix")), \
             patch("app.science_protocol.configure", side_effect=lambda: events.append("timing")):
            support.initialize("https://example.test", progress=lambda count, _: events.append(count))
        self.assertEqual(events, ["serial", 1, "phoenix", 2, "timing", 3])

    def test_frame_preparation_keeps_its_smaller_runtime(self):
        with patch.dict(os.environ), patch.object(Path, "mkdir"), patch.object(support, "install_serial_runtime") as serial, \
             patch.object(support, "install_phoenix_transport") as phoenix, \
             patch("app.science_protocol.configure") as configure:
            support.initialize(frame_preparation_only=True, progress=lambda *_: self.fail("No analysis steps"))
        serial.assert_called_once_with(frame_preparation_only=True)
        phoenix.assert_not_called()
        configure.assert_not_called()

    def test_interactive_review_configures_timing_without_importing_the_fitting_library(self):
        events = []
        with patch.dict(os.environ), patch.object(Path, "mkdir"), patch.object(support, "install_serial_runtime") as serial, \
             patch.object(support, "install_phoenix_transport") as phoenix, \
             patch("app.science_protocol.configure", side_effect=lambda: events.append("timing")):
            support.initialize(defer_fit=True, progress=lambda count, _: events.append(count))
        serial.assert_called_once_with(frame_preparation_only=True)
        phoenix.assert_not_called()
        self.assertEqual(events, [1, "timing", 2])
