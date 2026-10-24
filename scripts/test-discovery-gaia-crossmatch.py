"""Gaia release identity checks preserve native measurements and reject ambiguity."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import pandas as pd
from astropy.table import Table

from discovery_raven_inputs import GaiaCrossmatch, validate_gaia_crossmatch


class Crossmatch(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dr2, self.dr3 = '5546270558439614208', '5546270562740803968'
        self.table = Table({'dr2_source_id': [int(self.dr2)], 'dr3_source_id': [int(self.dr3)],
                            'angular_distance': [.3080523], 'magnitude_difference': [.0017023087],
                            'proper_motion_propagation': [True]})
        self.native = SimpleNamespace(
            query_tic_by_id=Mock(return_value=pd.DataFrame([{'ticid': 146261607, 'Gaia_id': self.dr2,
                                                           'ra': 123.5819, 'dec': -34.8193}])),
            query_Gaia_by_coords=Mock(return_value=pd.DataFrame([{'RUWE': 1.201, 'BP-RP': .8,
                      'Gmag': 10.178024, 'Plx': 1.0179}], index=[int(self.dr3)])))
        self.source = SimpleNamespace(Gaia_dr3_flag='dr2_dr3_mis', no_gaia_id=0,
                                     ruwe=1.201, bp_rp=.8, Gmag=10.178024, dist=1000/1.0179)
        self.gaia = Mock()
        self.gaia.launch_job.return_value.get_results.return_value = self.table
        self.audit = GaiaCrossmatch(self.temp.name, gaia=self.gaia)

    def test_verified_correspondence_preserves_native_values_and_reuses_receipt(self):
        before = vars(self.source).copy()
        receipt = self.audit.verify('146261607', self.source, self.native)
        self.assertEqual(vars(self.source), before)
        self.assertEqual(receipt['state'], 'verified_release_crossmatch')
        self.assertEqual(self.audit.verify('146261607', self.source, self.native), receipt)
        self.gaia.launch_job.assert_called_once()
        query = self.gaia.launch_job.call_args[0][0]
        self.assertIn('WHERE dr2_source_id = '+self.dr2+' OR dr3_source_id = '+self.dr3, query)

    def test_missing_ambiguous_wrong_or_rounded_ids_cannot_pass(self):
        for table in (self.table[:0], self.table[[0, 0]]):
            with self.assertRaisesRegex(ValueError, 'missing or ambiguous'):
                validate_gaia_crossmatch(table, self.dr2, self.dr3)
        with self.assertRaisesRegex(ValueError, 'does not match'):
            validate_gaia_crossmatch(self.table, self.dr2, '5546270562740803969')
        with self.assertRaisesRegex(ValueError, 'Invalid Gaia identifier'):
            validate_gaia_crossmatch(self.table, float(self.dr2), self.dr3)

    def test_changed_native_measurements_or_receipt_are_rejected(self):
        self.audit.verify('146261607', self.source, self.native)
        self.source.ruwe = 1.202
        with self.assertRaisesRegex(ValueError, 'measurements changed'):
            self.audit.verify('146261607', self.source, self.native)
        self.source.ruwe = 1.201
        path = Path(self.temp.name) / '146261607.ecsv'
        path.write_text(path.read_text()+'\n')
        with self.assertRaisesRegex(ValueError, 'receipt changed'):
            self.audit.verify('146261607', self.source, self.native)

    def test_unsupported_native_fallback_or_many_dr3_sources_are_rejected(self):
        self.source.Gaia_dr3_flag = 'no_dr3'
        with self.assertRaisesRegex(ValueError, 'eligible native'):
            self.audit.verify('146261607', self.source, self.native)
        self.source.Gaia_dr3_flag = 'dr2_dr3_mis'
        table = self.native.query_Gaia_by_coords.return_value
        self.native.query_Gaia_by_coords.return_value = pd.concat([table, table])
        with self.assertRaisesRegex(ValueError, 'unique nearby source'):
            self.audit.verify('146261607', self.source, self.native)


if __name__ == '__main__':
    unittest.main()
