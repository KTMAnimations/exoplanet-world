"""Exercise interruption and exact reuse through the real numerical runner."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np

SOURCE = Path(__file__).resolve().parents[1]


class PipelineResume(unittest.TestCase):
    def test_interrupted_pipeline_preserves_results_and_rejects_changed_photons(self):
        self.check_resume('individual-first')

    def test_interleaved_pipeline_resumes_after_a_dependent_profile_seed(self):
        self.check_resume('round-robin')

    def check_resume(self, execution_order):
        with tempfile.TemporaryDirectory(prefix='discovery-pipeline-resume-') as temporary:
            root = Path(temporary)
            prepared = root / 'prepared'; prepared.mkdir()
            inputs, tables = [], []
            rng = np.random.default_rng(9807)
            for sector, start in ((1, 0.), (2, 6.)):
                t = np.arange(start, start + 5., .02)
                f = 1 + rng.normal(0, .001, len(t)) - .006 * (abs((t - .37 + 1) % 2 - 1) < .06)
                tables.append(np.column_stack((t, f, f, np.full(len(t), .001), np.full(len(t), sector))))
                inputs.append({'metadata': {'sector': sector, 'input_cadences': len(t), 'retained_cadences': len(t)}})
            arrays = prepared / 'input-curves.npz'
            np.savez_compressed(arrays, rows=np.concatenate(tables),
                                columns=['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector'])
            (prepared / 'input-curves.json').write_text(json.dumps({'tic': '123', 'partition': 'development',
                'state': 'prepared', 'arrays_sha256': hashlib.sha256(arrays.read_bytes()).hexdigest(), 'inputs': inputs}))
            manifest = root / 'manifest.json'
            manifest.write_text(json.dumps({'tic': '123', 'partition': 'development',
                'options': {'period_min': .5, 'period_max': 5., 'trend_days': 2., 'mask_known': False},
                'reference_extraction': 'SPOC', 'reference_sectors': [1],
                'extractions': [{'name': 'SPOC', 'prepared': str(prepared)}]}))
            output = root / 'results'
            command = [sys.executable, '-u', str(SOURCE / 'scripts/run-discovery-pipeline.py'),
                       '--manifest', str(manifest), '--source', str(SOURCE), '--output', str(output), '--no-refinement',
                       '--execution-order', execution_order]
            with (root / 'stderr.log').open('w') as errors:
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors, text=True)
                try:
                    for line in process.stdout:
                        checkpoint = ('baseline-reference' if execution_order == 'individual-first'
                                      else 'fixed-biweight-quarter-day')
                        if '"' + checkpoint + '"' in line:
                            self.assertIsNone(process.poll())
                            process.terminate()
                            break
                    process.wait(timeout=30)
                finally:
                    if process.poll() is None:
                        process.kill(); process.wait(timeout=30)
                    process.stdout.close()
            self.assertFalse((output / 'complete.json').exists())
            saved = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (output / 'methods').glob('*.json')}
            self.assertTrue(saved)
            resumed = subprocess.run(command, text=True, capture_output=True, timeout=180)
            self.assertEqual(resumed.returncode, 0, resumed.stderr[-3000:])
            completed = json.loads((output / 'complete.json').read_text())
            failures = [json.loads(path.read_text()) for path in (output / 'methods').glob('*.json')
                        if json.loads(path.read_text())['state'] == 'failed']
            self.assertEqual(completed['states']['failed'], 0, failures)
            self.assertEqual(completed['methods'], 28)  # Reference + three groups x nine methods.
            for path, prior in saved.items():
                self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), prior)
            reused = subprocess.run(command, text=True, capture_output=True, timeout=30)
            self.assertEqual(reused.returncode, 0, reused.stderr)
            self.assertIn('"state": "reused"', reused.stdout)
            arrays.write_bytes(arrays.read_bytes() + b'changed')
            corrupted = subprocess.run(command, text=True, capture_output=True, timeout=30)
            self.assertNotEqual(corrupted.returncode, 0)
            self.assertIn('Prepared photons changed', corrupted.stderr)


if __name__ == '__main__':
    unittest.main()
