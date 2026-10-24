import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

SPEC = importlib.util.spec_from_file_location('campaign_study', Path(__file__).with_name('plan-discovery-campaign-study.py'))
study = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(study)


class CampaignStudy(unittest.TestCase):
    def prepare(self, root):
        folder = root / 'inputs/cases/123'
        folder.mkdir(parents=True)
        times = np.arange(0, 20, .02)
        rows = np.vstack([np.column_stack((times + offset, np.ones((len(times), 3)), np.full(len(times), sector)))
                          for sector, offset in ((1, 0), (2, 27), (3, 600))])
        path = folder / 'input-curves.npz'
        np.savez_compressed(path, rows=rows, columns=['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector'])
        products = [{'sequence_number': s} for s in (1, 2, 3)]
        metadata = {'state': 'prepared', 'tic': '123', 'partition': 'development',
                    'arrays_sha256': study.digest(path), 'inputs': [{'product': p} for p in products]}
        (folder / 'input-curves.json').write_text(json.dumps(metadata))
        manifest = root / 'manifest.json'
        case = {'tic': '123', 'partition': 'development', 'products': products,
                'search_options': {'period_min': .5, 'period_max': 15., 'trend_days': 2., 'mask_known': False},
                'references': [{'period': 3.14, 'epoch': 42}], 'original_candidates': [{'period': 7.8}]}
        manifest.write_text(json.dumps({'cases': [case]}))
        return [{'name': 'source', 'manifest': str(manifest), 'upstream': str(root / 'inputs')}], case

    def test_reference_changes_cannot_enter_search_manifests_or_select_groups(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            datasets, case = self.prepare(root)
            first = study.build_plan(datasets, root / 'output', ['original-deep'])
            case['references'] = [{'period': 999, 'epoch': -88}]
            case['original_candidates'] = []
            Path(datasets[0]['manifest']).write_text(json.dumps({'cases': [case]}))
            second = study.build_plan(datasets, root / 'output', ['original-deep'])
            self.assertEqual(first['tasks'], second['tasks'])
            self.assertEqual(first['coverage'], second['coverage'])
            self.assertNotEqual(first['datasets'], second['datasets'])
            for task in first['tasks']:
                emitted = study.read(task['manifest'])['cases'][0]
                self.assertNotIn('references', emitted)
                self.assertNotIn('original_candidates', emitted)
                self.assertEqual(task['profiles'], ['original-deep'])
            self.assertIn([1, 2], [study.read(t['manifest'])['cases'][0]['study_sectors'] for t in first['tasks']])

    def test_changed_photons_or_frozen_plan_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            datasets, _ = self.prepare(root)
            study.build_plan(datasets, root / 'output', ['original-deep'])
            path = root / 'inputs/cases/123/input-curves.npz'
            path.write_bytes(path.read_bytes() + b'changed')
            with self.assertRaisesRegex(ValueError, 'changed'):
                study.build_plan(datasets, root / 'output', ['original-deep'])
            path = root / 'frozen.json'
            study.write_frozen(path, {'value': 1})
            study.write_frozen(path, {'value': 1})
            with self.assertRaisesRegex(ValueError, 'Frozen plan changed'):
                study.write_frozen(path, {'value': 2})


if __name__ == '__main__':
    unittest.main()
