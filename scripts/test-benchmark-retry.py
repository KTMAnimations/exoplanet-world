#!/usr/bin/env python3
"""Keep retry selection operational and preserve both scientific attempts."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("benchmark_retry", Path(__file__).with_name("retry-discovery-benchmark.py"))
retry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(retry)


def records(path, values):
    path.write_text("".join(json.dumps(r) + "\n" for r in values))


class OperationalRetry(unittest.TestCase):
    def test_only_network_and_owned_cache_races_are_retryable(self):
        root = Path("/tmp/owned-benchmark")
        for message in ["ArchiveError: mast.stsci.edu could not be reached. Retry shortly.",
                        "ReadTimeout: connection ended", "FileNotFoundError: '" + str(root / "runtime/discovery/artifacts/search-cache/.search-x") + "'"]:
            self.assertTrue(retry.retryable(message, root), message)
        for message in ["ArchiveError: Fewer than 200 usable cadences remain after quality filtering.",
                        "BenchmarkTimeout: Production-equivalent per-target CPU/wall budget exceeded", "IndexError: no usable data",
                        "FileNotFoundError: '/missing-source/science.py'", "ArchiveError: FITS identity mismatch"]:
            self.assertFalse(retry.retryable(message, root), message)

    def test_labels_recoveries_and_flags_do_not_change_retry_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            hosts = [{"tic": "1", "partition": "sealed-test", "references": []}, {"tic": "2", "partition": "development", "references": []}]
            data = [{**hosts[0], "state": "failed", "error": "ArchiveError: mast.stsci.edu could not be reached. Retry shortly."},
                    {**hosts[1], "state": "complete", "candidates": [{"vetting": {"status": "concern"}}]}]
            path = root / "baseline.jsonl"
            records(path, data)
            selected = retry.select(root, "baseline", hosts)
            changed = copy.deepcopy(data)
            changed[0].update(scores=[{"recovered": True}], references=[{"disposition": "CP"}])
            changed[1]["candidates"][0]["vetting"]["status"] = "clear"
            records(path, changed)
            self.assertEqual(retry.select(root, "baseline", hosts), selected)
            self.assertEqual(selected[0]["tic"], "1")

    def test_incomplete_universe_and_partial_records_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder);path = root / "baseline.jsonl"
            records(path, [{"tic": "1", "state": "complete"}])
            with self.assertRaisesRegex(ValueError, "all declared first-pass"):
                retry.select(root, "baseline", [{"tic": "1"}, {"tic": "2"}])
            path.write_bytes(path.read_bytes() + b'{"tic":"2"')
            with self.assertRaisesRegex(ValueError, "Incomplete outcome"):
                list(retry.rows(path))

    def test_effective_dataset_keeps_every_host_and_immutable_first_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder);original = root / "baseline.jsonl"
            hosts = [{"tic": "1"}, {"tic": "2"}, {"tic": "3"}]
            retry.write(root / "baseline-hosts.json", hosts)
            data = [{"tic": "1", "state": "complete", "candidates": [{"rank": 1}]},
                    {"tic": "2", "state": "failed", "error": "ArchiveError: mast.stsci.edu could not be reached. Retry shortly."},
                    {"tic": "3", "state": "failed", "error": "ArchiveError: Fewer than 200 usable cadences remain after quality filtering."}]
            records(original, data);before = original.read_bytes()
            retry.write(root / "baseline-settings.json", {"source_files": {}, "search": {"period_min": .5}})
            retry.write(root / "baseline-operational-retry-settings.json", {"first_pass_sha256": retry.digest(original), "retry_hosts": ["2"]})
            recovered = {"tic": "2", "state": "complete", "candidates": [{"rank": 1}], "operational_retry": {"attempt": 1, "first_pass_error": data[1]["error"]}}
            records(root / "baseline-operational-retry.jsonl", [recovered])
            retry.materialize(root, "baseline", "effective")
            self.assertEqual(list(retry.rows(root / "effective.jsonl")), [data[0], recovered, data[2]])
            self.assertEqual(original.read_bytes(), before)
            settings = json.loads((root / "effective-settings.json").read_text())
            self.assertEqual(settings["operational_recovery"]["counts"], {"first_pass_complete": 1, "first_pass_failed": 2, "retry_complete": 1, "effective_complete": 2, "effective_failed": 1})

    def test_changed_public_bytes_are_not_credited_as_recovery(self):
        host = {"operational_retry": {"first_pass_input_sha256": ["old"]}}
        result = {"state": "complete", "inputs": [{"sha256": "new"}], "candidates": [{"rank": 1}], "scores": [{"recovered": True}]}
        class Execution:
            def run(self, _host, _root):
                return copy.deepcopy(result)
        old = retry.REUSE
        try:
            retry.REUSE = Execution()
            actual = retry.run(host, Path("/tmp/owned-benchmark"))
        finally:
            retry.REUSE = old
        self.assertEqual(actual["state"], "failed")
        self.assertTrue(actual["error"].startswith("InputMismatch:"))
        self.assertNotIn("candidates", actual)
        self.assertEqual(actual["scores"], [])


if __name__ == "__main__":
    unittest.main()
