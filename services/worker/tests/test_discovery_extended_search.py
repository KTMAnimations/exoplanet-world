"""Extended searches must be explicit and cannot reuse ordinary search records."""
import unittest
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
from pydantic import ValidationError

from app.discovery.api import SearchRequest
from app.discovery import archive, ledger, science, survey


class ExtendedSearchTests(unittest.TestCase):
    def test_wider_range_is_explicit_and_default_requests_stay_standard(self):
        values = {'targets': ['123'], 'sectors': [76]}
        self.assertFalse(SearchRequest(**values).extended_search)
        with self.assertRaises(ValidationError):
            SearchRequest(**values, period_max=60)
        self.assertTrue(SearchRequest(**values, period_max=60, extended_search=True).extended_search)

    def test_extension_keeps_reference_recent_and_early_products_without_duplicate_photons(self):
        products = [{'sequence_number': i, 't_max': 1000+i} for i in range(1,21)]
        requested = [products[5]]
        standard, old = archive.expand_products(requested, products)
        extended, coverage = archive.expand_products(requested, products, extended=True)
        self.assertEqual([p['sequence_number'] for p in standard], [6,*range(13,21)])
        self.assertEqual([p['sequence_number'] for p in extended], [1,2,3,4,6,*range(13,21)])
        self.assertEqual(coverage['standard_sectors'], [p['sequence_number'] for p in standard])
        self.assertNotIn('extended_search', old)
        self.assertTrue(coverage['extended_search'])
        self.assertEqual(len(extended), len({p['sequence_number'] for p in extended}))

    def test_ordinary_and_extended_evidence_cannot_collide_in_job_or_coverage_cache(self):
        request = {'targets': ['123'], 'sectors': [76], 'source': 'auto', 'period_min': .5,
                   'period_max': 15, 'trend_days': 2, 'mask_known': False}
        self.assertEqual(ledger.request_key(request), ledger.request_key({**request,'extended_search':False}))
        self.assertNotEqual(ledger.request_key(request), ledger.request_key({**request,'extended_search':True}))
        self.assertEqual(ledger.science_configuration(request), ledger.science_configuration({**request,'extended_search':False}))
        self.assertNotEqual(ledger.science_configuration(request), ledger.science_configuration({**request,'extended_search':True}))

    def test_explicit_mode_uses_the_qualified_full_coverage_engine(self):
        curves, known, options = [object()], {'signals': []}, {'extended_search': True, 'period_max': 60}
        with patch('app.discovery.history.search', return_value={'algorithm':'extended'}) as compute:
            self.assertEqual(science.search(curves,known,options,lambda *_:None),{'algorithm':'extended'})
        self.assertEqual(compute.call_args.args[:3], (curves,known,options))

    def test_extended_results_never_enter_legacy_automatic_survey_reuse(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT':tmp}):
            folder=archive.root()/'jobs'/'owner'/'job';folder.mkdir(parents=True)
            archive.atomic_json(folder/'job.json', {'survey':True,'extended_search':True,'state':'complete',
                'targets':['123'],'sectors':[76],'source':'auto','period_min':.5,'period_max':15,
                'trend_days':2,'mask_known':False})
            survey.reuse_legacy(SimpleNamespace())
            self.assertFalse((archive.root()/'shared'/'entries').exists())


if __name__=='__main__':unittest.main()
