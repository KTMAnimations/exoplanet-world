"""Scientific input, identity, transport and reuse failure tests (isolated RAVEN env)."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import Mock
import warnings

import astropy.units as u
from astropy.table import Table
from astroquery.exceptions import MaxResultsWarning

from discovery_raven_inputs import (REVISION, TicConeTransport, assess_feature_domains, assess_posteriors, sha, validate_lightcurves,
                                    validate_manifest, validate_posteriors, verify_release)


class Inputs(unittest.TestCase):
    def test_native_radius_training_domain_retains_every_hypothesis(self):
        values = [.99, 1., 16., 16.01, 19.277836821816425, None, float('nan'), True]
        data = self.manifest()
        data['candidates'] = [{**data['candidates'][0], 'id': str(i)} for i in range(len(values))]
        rows = validate_manifest(data)
        assess_feature_domains(rows, {i + 1: {'prad': value} for i, value in enumerate(values)})
        self.assertEqual([r['state'] for r in rows],
            ['unsupported', 'pending', 'pending', 'unsupported', 'unsupported',
             'incomplete', 'incomplete', 'incomplete'])
        self.assertEqual(len(rows), len(values))
        self.assertEqual(rows[4]['model_domain']['implied_radius_earth'], values[4])
        self.assertNotIn('result', rows[4])
        valid = dict.fromkeys(('EB', 'HEB', 'BEB', 'HTP', 'NTP', 'NEB', 'NHEB', 'NSFP', 'RAVEN'), .9)
        assess_posteriors(rows, {2: valid, 3: valid})
        self.assertEqual([r['state'] for r in rows[:5]],
                         ['unsupported', 'assessed', 'assessed', 'unsupported', 'unsupported'])
        json.dumps(rows, allow_nan=False)
        with self.assertRaisesRegex(ValueError, 'feature identities'):
            assess_feature_domains(validate_manifest(self.manifest()), {2: {'prad': 3.}})

    def test_incomplete_posterior_does_not_hide_later_valid_candidate(self):
        data = self.manifest()
        data['candidates'] = [{**data['candidates'][0], 'id': str(i)} for i in range(4)]
        data['candidates'][3]['depth_ppm'] = 100
        rows = validate_manifest(data)
        valid = dict.fromkeys(('EB', 'HEB', 'BEB', 'HTP', 'NTP', 'NEB', 'NHEB', 'NSFP', 'RAVEN'), .9)
        incomplete = assess_posteriors(rows, {1: {**valid, 'BEB': float('nan')}, 3: valid})
        self.assertEqual(incomplete, ['0', '1'])
        self.assertEqual([r['state'] for r in rows], ['incomplete', 'incomplete', 'assessed', 'unsupported'])
        self.assertEqual(rows[2]['result'], valid)
        self.assertIn('BEB', rows[0]['error'])
        self.assertIn('Missing native posterior row', rows[1]['error'])
        self.assertNotIn('result', rows[0])
        json.dumps(rows, allow_nan=False)
        with self.assertRaisesRegex(ValueError, 'Unexpected native'):
            assess_posteriors(validate_manifest(self.manifest()), {2: valid})

    def test_finite_aggregate_cannot_hide_missing_scenario(self):
        row = dict.fromkeys(('EB', 'HEB', 'BEB', 'HTP', 'NTP', 'NEB', 'NHEB', 'NSFP', 'RAVEN'), .9)
        self.assertEqual(validate_posteriors(row), row)
        row['BEB'] = float('nan')
        with self.assertRaisesRegex(ValueError, 'incomplete posterior'):
            validate_posteriors(row)
        del row['BEB']
        with self.assertRaisesRegex(ValueError, 'Missing posterior'):
            validate_posteriors(row)

    def manifest(self):
        return {'schema': 1, 'tic': '123', 'proposal_origin': 'blind_search', 'candidates': [
            {'id': 'blind-1', 'period_days': 3, 'epoch_bjd_tdb': 2459000,
             'duration_days': .1, 'depth_ppm': 400}]}

    def test_units_identity_and_unsupported_are_explicit(self):
        data = self.manifest()
        data['candidates'].extend([
            {**data['candidates'][0], 'id': 'shallow', 'depth_ppm': 200},
            {**data['candidates'][0], 'id': 'long', 'period_days': 20}])
        rows = validate_manifest(data)
        self.assertEqual([r['state'] for r in rows], ['pending', 'unsupported', 'unsupported'])
        data['candidates'][0]['epoch_bjd_tdb'] = 2000
        with self.assertRaisesRegex(ValueError, 'units'):
            validate_manifest(data)
        data = self.manifest()
        data['candidates'].append(data['candidates'][0].copy())
        with self.assertRaisesRegex(ValueError, 'unique'):
            validate_manifest(data)
        data = self.manifest()
        data['candidates'][0]['duration_days'] = float('nan')
        with self.assertRaisesRegex(ValueError, 'Nonfinite'):
            validate_manifest(data)

    def test_exact_id_cone_and_integrity_checked_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            mast, catalogs = Mock(), Mock()
            mast.service_request.return_value = Table({'ID': ['123'], 'ra': [12.3], 'dec': [-21.]})
            cone = Table({'ID': ['456', '123'], 'ra': [12.31, 12.3], 'dec': [-21., -21.],
                          'unmodified_extra_column': [9, 8]})
            catalogs.query_region.return_value = cone
            query = TicConeTransport(tmp, mast=mast, catalogs=catalogs)
            result = query('TIC 123', catalog='Tic', radius=168*u.arcsec)
            self.assertEqual(result.colnames, cone.colnames)
            self.assertEqual(list(result['ID']), ['456', '123'])
            args = mast.service_request.call_args.args
            self.assertEqual(args[1]['filters'], [{'paramName': 'ID', 'values': ['123']}])
            coord = catalogs.query_region.call_args.args[0]
            self.assertEqual(coord.ra.deg, 12.3)
            self.assertEqual(coord.dec.deg, -21.)
            query('TIC 123', catalog='Tic', radius=168*u.arcsec)
            self.assertEqual(mast.service_request.call_count, 1)
            self.assertEqual(catalogs.query_region.call_count, 1)
            (Path(tmp)/'123.ecsv').write_text('changed')
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                query('TIC 123', catalog='Tic', radius=168*u.arcsec)

    def test_ambiguous_missing_and_truncated_catalog_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            mast, catalogs = Mock(), Mock()
            query = TicConeTransport(tmp, mast=mast, catalogs=catalogs)
            mast.service_request.return_value = Table({'ID': ['456'], 'ra': [12.3], 'dec': [-21.]})
            with self.assertRaisesRegex(ValueError, 'ambiguous'):
                query('TIC 123', catalog='Tic', radius=168*u.arcsec)
            mast.service_request.return_value = Table({'ID': ['123'], 'ra': [12.3], 'dec': [-21.]})
            catalogs.query_region.return_value = Table({'ID': ['456']})
            with self.assertRaisesRegex(ValueError, 'Target missing'):
                query('TIC 123', catalog='Tic', radius=168*u.arcsec)
            def truncated(*args, **kwargs):
                warnings.warn('Truncated', MaxResultsWarning)
                return Table({'ID': ['123']})
            catalogs.query_region.side_effect = truncated
            with self.assertRaises(MaxResultsWarning):
                query('TIC 123', catalog='Tic', radius=168*u.arcsec)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_unreceipted_models_and_changed_source_rejected_before_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = ['CandidateSet/CandidateSet.py', 'CandidateSet/ML_Classification.py',
                     'CandidateSet/utils.py', 'Priors/priorutils.py', 'Priors/hsu19_occrates.txt',
                     'Input/SPOC_sectors.csv', 'TrainingSet/Output/detection_factors_New.csv']
            for scenario in ('EB', 'TRIPLE', 'BEB', 'PIB', 'NPLA', 'NEB', 'NTRIPLE', 'NSFP'):
                for suffix in ('_New_GP.pt', '_New_XGB.json', '_New_transformer.pkl',
                               '_SOM_New.txt', '_SOM_proportions_New.npy'):
                    files.append(f'TrainingSet/Output/PLA-{scenario}{suffix}')
            entries = []
            for name in files:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'fixture is never imported')
                entries.append({'path': name, 'sha256': sha(path)})
            receipt = root / 'receipt.json'
            receipt.write_text(json.dumps({'revision': REVISION, 'files': entries}))
            verify_release(root, [receipt])
            receipt.write_text(json.dumps({'revision': REVISION, 'files': entries[:-1]}))
            with self.assertRaisesRegex(ValueError, 'Missing required'):
                verify_release(root, [receipt])
            receipt.write_text(json.dumps({'revision': REVISION, 'files': entries}))
            (root / files[0]).write_text('modified source')
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                verify_release(root, [receipt])

    def test_fits_identity_cadence_and_time_contract(self):
        from astropy.io import fits
        import numpy as np
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'hlsp_tess-spoc_tess_phot_0000000000000123-s0039_tess_v1_lc.fits'
            primary = fits.PrimaryHDU()
            for key, value in {'TICID': 123, 'SECTOR': 39, 'CAMERA': 3, 'CCD': 1}.items():
                primary.header[key] = value
            columns = [fits.Column(name=name, array=np.ones(4), format='D') for name in
                       ('TIME', 'PDCSAP_FLUX', 'PDCSAP_FLUX_ERR', 'MOM_CENTR1', 'MOM_CENTR2')]
            table = fits.BinTableHDU.from_columns(columns)
            for key, value in {'TIMESYS': 'TDB', 'BJDREFI': 2457000, 'TIMEDEL': 600/86400}.items():
                table.header[key] = value
            hdus = fits.HDUList([primary, table, fits.ImageHDU(np.ones((2, 2)))])
            def manifest():
                hdus.writeto(path, overwrite=True)
                return {'tic': '123', 'lightcurves': [{'path': str(path), 'sha256': sha(path)}]}
            self.assertEqual(validate_lightcurves(manifest())[0]['sector'], 39)
            primary.header['TICID'] = 124
            with self.assertRaisesRegex(ValueError, 'Wrong TIC'):
                validate_lightcurves(manifest())
            primary.header['TICID'] = 123
            table.header['TIMEDEL'] = 120/86400
            with self.assertRaisesRegex(ValueError, 'cadence'):
                validate_lightcurves(manifest())
            table.header['TIMEDEL'] = 600/86400
            table.header['TIMESYS'] = 'UTC'
            with self.assertRaisesRegex(ValueError, 'time convention'):
                validate_lightcurves(manifest())


if __name__ == '__main__':
    unittest.main()
