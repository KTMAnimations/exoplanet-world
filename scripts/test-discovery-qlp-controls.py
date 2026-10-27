import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

spec = importlib.util.spec_from_file_location('qlp', Path(__file__).with_name('audit-discovery-qlp-controls.py'))
qlp = importlib.util.module_from_spec(spec); spec.loader.exec_module(qlp)


class InventoryTests(unittest.TestCase):
    def test_same_sector_preferred_and_original_byte_hash_not_reused(self):
        host = {'tic': '123', 'selected_sectors': [10], 'products': [{'dataURL': 'original'}],
                'input_sha256': {'original': 'a'*64}, 'star': {'radius': 1},
                'references': [{'tfopwg_disp': 'CP', 'pl_orbper': 2, 'pl_tranmid': 2457001, 'pl_trandurh': 2}]}
        products = [{'target_name': '123', 'provenance_name': 'QLP', 'sequence_number': sector,
                     'dataURL': f'sector{sector}_llc.fits'} for sector in (10, 20)]
        with TemporaryDirectory() as folder:
            path = Path(folder)/'catalog.json'; path.write_text(json.dumps(products))
            controls, receipt = qlp.inventory([host], [path])
        self.assertEqual(controls[0]['selected_sectors'], [10])
        self.assertNotIn('input_sha256', controls[0])
        self.assertEqual(controls[0]['original_products'], host['products'])
        self.assertEqual(controls[0]['references'], host['references'])
        self.assertEqual(receipt['counts']['in_scope_scorable_hosts_with_same_sector_qlp'], 1)
        self.assertIn('input_sha256', host)  # Caller input is unchanged.

    def test_inventory_does_not_promote_unconfirmed_or_missing_timing(self):
        hosts = [{'tic': str(i), 'selected_sectors': [1], 'products': [],
                  'references': [{'tfopwg_disp': label, 'pl_orbper': 2}]} for i, label in [(1, 'PC'), (2, 'CP')]]
        products = [{'target_name': str(i), 'provenance_name': 'QLP', 'sequence_number': 1,
                     'dataURL': f'{i}_llc.fits'} for i in (1, 2)]
        with TemporaryDirectory() as folder:
            path = Path(folder)/'catalog.json'; path.write_text(json.dumps(products))
            controls, receipt = qlp.inventory(hosts, [path])
        self.assertEqual([h['tic'] for h in controls], ['2'])
        self.assertFalse(controls[0]['in_scope_scorable_reference'])
        self.assertEqual(receipt['counts']['in_scope_scorable_hosts_with_qlp_inventory'], 0)


if __name__ == '__main__':
    unittest.main()
