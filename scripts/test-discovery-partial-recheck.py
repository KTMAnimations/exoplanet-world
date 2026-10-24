"""Verify terminal partial search reuse without manufacturing host completion."""
import fcntl
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np

SOURCE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('recheck', SOURCE / 'scripts/recheck-discovery-fitted-vetting.py')
recheck = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recheck)


def read(path):
    return json.loads(path.read_text())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PartialRecheck(unittest.TestCase):
    def test_explicit_terminal_receipt_and_quiescent_source_are_required(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ('settings', 'index'):
                (root / (name + '.json')).write_text('{}')
            outcome = root / 'outcome.json'
            outcome.write_text('{"state":"running"}')
            with self.assertRaisesRegex(ValueError, 'explicit terminal'):
                recheck.prior_evidence(root, read, sha)
            with self.assertRaisesRegex(ValueError, 'recorded terminal'):
                recheck.prior_evidence(root, read, sha, outcome)
            outcome.write_text('{"state":"timeout"}')
            with (root / '.lock').open('a') as writer:
                fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaises(BlockingIOError):
                    recheck.prior_evidence(root, read, sha, outcome)
            evidence, guard = recheck.prior_evidence(root, read, sha, outcome)
            try:
                self.assertEqual(evidence['previous_state'], 'partial')
                self.assertIsNone(evidence['previous_complete_sha256'])
                with (root / '.lock').open('a') as writer:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                guard.close()

    def test_real_interrupted_search_can_vet_saved_method_without_resuming_search(self):
        with tempfile.TemporaryDirectory(prefix='discovery-partial-recheck-') as temporary:
            root = Path(temporary)
            prepared = root / 'prepared'
            prepared.mkdir()
            t = np.arange(0., 8., .02)
            f = 1 + np.random.default_rng(814).normal(0, .001, len(t))
            f -= .006 * (abs((t - .37 + 1) % 2 - 1) < .06)
            arrays = prepared / 'input-curves.npz'
            np.savez_compressed(arrays, rows=np.column_stack((t, f, f, np.full(len(t), .001), np.ones(len(t)))),
                                columns=['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector'])
            (prepared / 'input-curves.json').write_text(json.dumps({'tic': '123', 'partition': 'development',
                'state': 'prepared', 'arrays_sha256': sha(arrays), 'inputs': [{'metadata': {
                    'sector': 1, 'input_cadences': len(t), 'retained_cadences': len(t)}}]}))
            manifest = root / 'manifest.json'
            manifest.write_text(json.dumps({'tic': '123', 'partition': 'development',
                'options': {'period_min': .5, 'period_max': 5., 'trend_days': 2., 'mask_known': False},
                'reference_extraction': 'SPOC', 'reference_sectors': [1],
                'star': {'radius': 1., 'mass': 1., 'teff': 5700., 'tmag': 10.},
                'extractions': [{'name': 'SPOC', 'prepared': str(prepared)}]}))
            prior = root / 'prior'
            command = [sys.executable, '-u', str(SOURCE / 'scripts/run-discovery-pipeline.py'),
                       '--manifest', str(manifest), '--source', str(SOURCE), '--output', str(prior)]
            with (root / 'stderr.log').open('w') as errors:
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors, text=True)
                try:
                    for line in process.stdout:
                        if '"baseline-reference"' in line:
                            process.terminate()
                            break
                    process.wait(timeout=30)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=30)
                    process.stdout.close()
            self.assertFalse((prior / 'complete.json').exists())
            terminal = root / 'outcome.json'
            terminal.write_text(json.dumps({'state': 'failed', 'reason': 'Deliberate test interruption', 'exit_code': process.returncode}))
            index = read(prior / 'index.json')
            identity = next(k for k in index if read(prior / 'methods' / (k + '.json'))['profile'] == 'baseline-reference')
            before = {p: (sha(p), p.stat().st_mtime_ns) for p in prior.glob('*.json')}
            before.update({p: (sha(p), p.stat().st_mtime_ns) for p in (prior / 'methods').glob('*.json')})
            output = root / 'checks'
            command = [sys.executable, str(SOURCE / 'scripts/recheck-discovery-fitted-vetting.py'),
                       '--manifest', str(manifest), '--source', str(SOURCE), '--prior', str(prior),
                       '--output', str(output), '--include-original', '--method-ids', identity,
                       '--partial-outcome', str(terminal)]
            result = subprocess.run(command, capture_output=True, text=True, timeout=180)
            self.assertEqual(result.returncode, 0, result.stderr[-3000:])
            complete = read(output / 'complete.json')
            self.assertEqual(complete['previous_state'], 'partial')
            self.assertEqual(complete['methods'], 1)
            self.assertIsNone(read(output / 'settings.json')['previous_complete_sha256'])
            self.assertFalse((prior / 'complete.json').exists())
            original = read(prior / 'methods' / (identity + '.json'))
            checked = read(output / 'methods' / (identity + '.json'))
            self.assertEqual(checked['cadence_identity'], original['result']['cadence_identity'])
            # Reconstructing saved photons must preserve the whole numerical
            # assessment, including partial-source lineage, without BLS.
            replay_output = root / 'replayed'
            replay_command = list(command)
            replay_command[replay_command.index('--output') + 1] = str(replay_output)
            replay_command.append('--reuse-photometry')
            replayed = subprocess.run(replay_command, capture_output=True, text=True, timeout=60)
            self.assertEqual(replayed.returncode, 0, replayed.stderr[-3000:])
            self.assertEqual(read(replay_output / 'methods' / (identity + '.json')), checked)
            self.assertEqual(read(replay_output / 'complete.json')['previous_state'], 'partial')
            self.assertEqual(read(replay_output / 'settings.json')['photometry_replay_sha256'],
                             sha(SOURCE / 'scripts/discovery_photometry_replay.py'))
            for path, expected in before.items():
                self.assertEqual((sha(path), path.stat().st_mtime_ns), expected)
            # A crash after saving the last method must not trigger more search.
            (output / 'complete.json').unlink()
            reused = subprocess.run(command, capture_output=True, text=True, timeout=30)
            self.assertEqual(reused.returncode, 0, reused.stderr[-1500:])
            self.assertEqual(read(output / 'complete.json')['methods'], 1)
            terminal.write_text('{"state":"timeout","changed":true}')
            changed = subprocess.run(command, capture_output=True, text=True, timeout=30)
            self.assertNotEqual(changed.returncode, 0)
            self.assertIn('Frozen recheck changed', changed.stderr)


if __name__ == '__main__':
    unittest.main()
