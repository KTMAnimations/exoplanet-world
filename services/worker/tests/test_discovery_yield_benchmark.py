"""A replay must keep frozen public selection and reject changed photons."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('yield_benchmark', ROOT/'scripts/benchmark-discovery-yield.py')
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


class YieldBenchmarkTests(unittest.TestCase):
    def test_restore_never_refreshes_selection_stars_or_unavailable_cases(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ):
            root = Path(tmp); fits = root/'input.fits'; fits.write_bytes(b'frozen public input')
            manifest = {'policy': {'period_max': 60}, 'inputs': [
                {'tic': '123', 'state': 'ready', 'star': {'radius': .8}, 'products': [
                    {'product': {'dataURL': 'pinned-uri'}, 'path': 'old-host-path',
                     'sha256': benchmark.digest(fits.read_bytes())}]},
                {'tic': '456', 'state': 'unavailable', 'error': 'Original service outage', 'products': []}]}
            source = root/'manifest.json'; source.write_text(json.dumps(manifest)); raw = source.read_bytes()
            output = root/'restored'
            os.environ.update(EXORELAY_WORK_ROOT='/unused-live-root', EXOPLANET_WORLD_WORK_ROOT='/unused-live-root')
            with patch('app.discovery.archive.download_product', return_value=fits) as download:
                benchmark.fetch(SimpleNamespace(manifest=source, output=output))
            restored = json.loads((output/'manifest.json').read_text())
            self.assertEqual(download.call_count, 1)
            self.assertEqual(restored['inputs'][0]['star'], manifest['inputs'][0]['star'])
            self.assertEqual(restored['inputs'][1], manifest['inputs'][1])
            self.assertEqual(source.read_bytes(), raw)
            for key in ('EXORELAY_WORK_ROOT', 'EXOPLANET_WORLD_WORK_ROOT'):
                self.assertEqual(os.environ[key], str((output/'archive-runtime').resolve()))

    def test_changed_fits_cannot_produce_a_restored_manifest(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ):
            root = Path(tmp); fits = root/'input.fits'; fits.write_bytes(b'reprocessed')
            source = root/'manifest.json'
            source.write_text(json.dumps({'inputs': [{'state': 'ready', 'products': [
                {'product': {'dataURL': 'pinned-uri'}, 'sha256': benchmark.digest(b'original')}]}]}))
            with patch('app.discovery.archive.download_product', return_value=fits):
                with self.assertRaisesRegex(ValueError, 'differ from the frozen input'):
                    benchmark.fetch(SimpleNamespace(manifest=source, output=root/'restored'))
            self.assertFalse((root/'restored/manifest.json').exists())


if __name__ == '__main__':
    unittest.main()
