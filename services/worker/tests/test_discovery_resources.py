import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from local_runner import discovery_resources as limits


class DiscoveryResourcesTests(unittest.TestCase):
    def configured(self, cpus=14, total=48, available=16, requested=None):
        env = {} if requested is None else {'EXOPLANET_WORLD_LOCAL_DISCOVERY_WORKERS': str(requested)}
        with patch.dict(os.environ, env, clear=True), patch.object(limits, 'cpu_count', return_value=cpus), \
                patch.object(limits, 'memory', return_value=(None if total is None else total * limits.GIB,
                                                          None if available is None else available * limits.GIB)):
            return limits.resources()

    def test_auto_uses_available_memory_and_keeps_headroom(self):
        self.assertEqual(self.configured(available=8)['workers'], 6)
        self.assertEqual(self.configured(available=16)['workers'], 14)
        self.assertEqual(self.configured(available=1)['workers'], 1)
        self.assertEqual(self.configured(available=0)['workers'], 1)

    def test_auto_obeys_cpu_and_hard_process_count_bounds(self):
        self.assertEqual(self.configured(cpus=4, available=40)['workers'], 4)
        self.assertEqual(self.configured(cpus=128, total=256, available=200)['workers'], 32)

    def test_explicit_limit_is_bounded_by_cpus_physical_memory_and_process_count(self):
        self.assertEqual(self.configured(requested=14)['workers'], 14)
        self.assertEqual(self.configured(requested=99)['workers'], 14)
        self.assertEqual(self.configured(cpus=64, total=16, requested=64)['workers'], 5)
        self.assertEqual(self.configured(cpus=64, total=256, requested=64)['workers'], 32)
        self.assertEqual(self.configured(requested=2)['workers'], 2)
        self.assertEqual(self.configured(requested=0)['workers'], 1)
        self.assertEqual(self.configured(requested=-10)['workers'], 1)

    def test_unknown_memory_and_invalid_setting_are_conservative(self):
        self.assertEqual(self.configured(total=None, available=None)['workers'], 1)
        self.assertEqual(self.configured(total=None, available=None, requested=14)['workers'], 1)
        self.assertEqual(self.configured(available=None)['workers'], 1)
        self.assertEqual(self.configured(available=8, requested='invalid')['workers'], 6)

    def test_linux_uses_available_rather_than_just_free_pages(self):
        with patch.object(limits.sys, 'platform', 'linux'), patch.object(Path, 'read_text',
                return_value='MemTotal:       16777216 kB\nMemFree:        1024 kB\nMemAvailable:   8388608 kB\n'):
            self.assertEqual(limits.memory(), (16 * limits.GIB, 8 * limits.GIB))

    def test_macos_does_not_double_count_purgeable_pages(self):
        output = ('Mach Virtual Memory Statistics: (page size of 16384 bytes)\n'
                  'Pages free: 100.\nPages inactive: 200.\nPages speculative: 30.\nPages purgeable: 200.\n')
        with patch.object(limits.sys, 'platform', 'darwin'), patch.object(limits, '_command',
                side_effect=[str(48 * limits.GIB), output]):
            self.assertEqual(limits.memory(), (48 * limits.GIB, 330 * 16384))

    def test_malformed_or_failed_memory_probe_does_not_expand_workers(self):
        with patch.object(limits.sys, 'platform', 'darwin'), patch.object(limits, '_command', return_value='bad'), \
                patch.object(limits.os, 'sysconf', side_effect=ValueError):
            self.assertEqual(limits.memory(), (None, None))
        with patch.object(limits.sys, 'platform', 'linux'), patch.object(Path, 'read_text', side_effect=OSError), \
                patch.object(limits.os, 'sysconf', side_effect=ValueError):
            self.assertEqual(limits.memory(), (None, None))

    def test_cpu_affinity_and_missing_cpu_inventory(self):
        with patch.object(limits.os, 'cpu_count', return_value=64), \
                patch.object(limits.os, 'sched_getaffinity', return_value={2, 3}, create=True):
            self.assertEqual(limits.cpu_count(), 2)
        with patch.object(limits.os, 'cpu_count', return_value=None), \
                patch.object(limits.os, 'sched_getaffinity', side_effect=OSError, create=True):
            self.assertEqual(limits.cpu_count(), 1)

    def test_child_rss_uses_resident_bytes_and_handles_exit(self):
        with patch.object(limits.sys, 'platform', 'linux'), patch.object(Path, 'read_text', return_value='VmRSS: 1234 kB\n'):
            self.assertEqual(limits.process_rss_bytes(123), 1234 * 1024)
        with patch.object(limits.sys, 'platform', 'darwin'), patch.object(limits, '_command', return_value=' 1234\n'):
            self.assertEqual(limits.process_rss_bytes(123), 1234 * 1024)
        with patch.object(limits.sys, 'platform', 'linux'), patch.object(Path, 'read_text', side_effect=FileNotFoundError):
            self.assertIsNone(limits.process_rss_bytes(123))

    def test_evidence_quota_scales_with_job_budget(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(limits.evidence_budget(1), 2 * limits.GIB)
            self.assertEqual(limits.evidence_budget(14), 14 * limits.GIB)
            with patch.dict(os.environ, {'EXOPLANET_WORLD_DISCOVERY_JOB_BYTES': str(limits.GIB)}):
                self.assertEqual(limits.evidence_budget(14), 28 * limits.GIB)


if __name__ == '__main__':
    unittest.main()
