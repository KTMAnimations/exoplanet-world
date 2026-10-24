#!/usr/bin/env python3
"""Protect durable benchmark records and prevent simultaneous resume writers."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("resume-discovery-benchmark.py")
spec = importlib.util.spec_from_file_location("benchmark_resume", SCRIPT)
resume = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resume)


class ResumeSafety(unittest.TestCase):
    def test_complete_failures_are_preserved_and_only_incomplete_tail_is_repaired(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "outcomes.jsonl"
            complete = (json.dumps({"tic": "1", "state": "complete"}) + "\n" + json.dumps({"tic": "2", "state": "failed"}) + "\n").encode()
            tail = b'{"tic": "3", "state": '
            path.write_bytes(complete + tail)
            self.assertEqual(resume.completed(path), {"1", "2"})
            self.assertEqual(path.read_bytes(), complete + tail)
            self.assertEqual(resume.completed(path, repair=True), {"1", "2"})
            self.assertEqual(path.read_bytes(), complete)
            self.assertEqual(next(Path(folder).glob("*.partial-*")).read_bytes(), tail)

    def test_duplicate_complete_outcomes_fail_without_repairing_source(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "outcomes.jsonl"
            original = b'{"tic":"1"}\n{"tic":"1"}\n'
            path.write_bytes(original)
            with self.assertRaisesRegex(ValueError, "Duplicate complete host"):
                resume.completed(path, repair=True)
            self.assertEqual(path.read_bytes(), original)

    def test_live_previous_parent_is_rejected_before_any_file_access(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--root", "/missing-owned-benchmark", "--source", "/missing-source",
            "--catalog-harness", "/missing-harness", "--ses-accelerator", "/missing-accelerator", "--name", "baseline",
            "--workers", "1", "--previous-pid", str(os.getpid())], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("previous benchmark parent is still live", result.stderr)
        self.assertNotIn("FileNotFoundError", result.stderr)


if __name__ == "__main__":
    unittest.main()
