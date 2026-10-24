import copy
import unittest
from unittest.mock import patch

from app.discovery.coverage_inputs import plan_inputs, resolve_inputs


def product(sector, pipeline='SPOC', *, version=1, obsid=None, tic='123'):
    prefixes = {'SPOC': 'mast:TESS/product/', 'TESS-SPOC': 'mast:HLSP/tess-spoc/', 'QLP': 'mast:HLSP/qlp/'}
    return {'target_name': tic, 'sequence_number': sector, 'provenance_name': pipeline,
            'dataURL': prefixes[pipeline] + f's{sector}_v{version:02d}_lc.fits',
            't_exptime': 120 if pipeline == 'SPOC' else 600,
            'obsid': obsid if obsid is not None else sector * 10 + version}


class CoverageInputsTests(unittest.TestCase):
    def test_reference_unchanged_and_alternate_pipeline_photons_separate(self):
        reference = [product(1)]
        rows = [product(1, version=2), product(2), product(1, 'QLP'), product(2, 'QLP')]
        original = copy.deepcopy((reference, rows))
        plan = plan_inputs('123', reference, rows)
        groups = {g['name']: g for g in plan['extractions']}
        self.assertEqual(groups['reference']['products'], reference)
        self.assertEqual(groups['SPOC']['products'][0], rows[0])
        self.assertEqual(groups['QLP']['sectors'], [1, 2])
        self.assertEqual(plan['available_sectors'], [1, 2])
        self.assertEqual(len(plan['reference_products_absent_from_inventory']), 1)
        self.assertEqual((reference, rows), original)

    def test_duplicate_group_and_duplicate_sector_versions_are_not_extra_photons(self):
        first = product(1, version=2)
        plan = plan_inputs('123', [first], [product(1), first, first])
        self.assertEqual(len(plan['extractions']), 1)
        self.assertEqual(plan['extractions'][0]['equivalent_inventory_groups'], ['SPOC'])

    def test_identity_failures_are_not_silent_missing_coverage(self):
        for reference, inventory in (([product(1), product(1)], []),
                                     ([product(1, tic='456')], []),
                                     ([product(1)], [product(2, tic='456')]),
                                     ([product(1)], [product(0)]),
                                     ([product(1)], [product(2.5)])):
            with self.assertRaises(ValueError):
                plan_inputs('123', reference, inventory)

    def test_complete_pagination_includes_alternate_extractions(self):
        pages = [{'paging': {'pagesFiltered': 2}, 'data': [product(1)]},
                 {'paging': {'pagesFiltered': 2}, 'data': [product(1, 'TESS-SPOC'), product(2, 'QLP')]}]
        with patch('app.discovery.coverage_inputs.archive.observations', side_effect=pages) as query:
            plan, rows = resolve_inputs('123', [product(1)])
        self.assertEqual(len(rows), 3)
        self.assertEqual({g['name'] for g in plan['extractions']}, {'reference', 'TESS-SPOC', 'QLP'})
        self.assertEqual(query.call_args_list[-1].kwargs['page'], 2)


if __name__ == '__main__':
    unittest.main()
