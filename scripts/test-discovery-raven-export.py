"""Scientific identity and completeness checks for blind RAVEN handoff."""
import copy
import fcntl
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from astropy.io import fits

spec = importlib.util.spec_from_file_location('exporter', Path(__file__).with_name('export-discovery-raven.py'))
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)


def candidate(rank=1, depth=400):
    return {'rank': rank, 'period_days': 2. + rank, 'epoch_btjd': 2000.,
            'duration_hours': 2., 'depth_ppm': depth, 'vetting': {'status': 'concern'}}


class Export(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.search, self.prepared, self.fits = (self.root / name for name in ('search', 'prepared', 'fits'))
        for path in (self.search / 'methods', self.prepared, self.fits):
            path.mkdir(parents=True)
        self.inputs = []
        for sector in (1, 2, 99):
            name = f'hlsp_tess-spoc_tess_phot_0000000000000123-s{sector:04}_tess_v1_lc.fits'
            path = self.fits / name
            primary = fits.PrimaryHDU()
            for key, value in {'TICID': 123, 'SECTOR': sector, 'CAMERA': 1, 'CCD': 1}.items():
                primary.header[key] = value
            table = fits.BinTableHDU.from_columns([fits.Column(name=name, format='D', array=np.ones(4))
                for name in ('TIME', 'PDCSAP_FLUX', 'PDCSAP_FLUX_ERR', 'MOM_CENTR1', 'MOM_CENTR2')])
            for key, value in {'TIMESYS': 'TDB', 'BJDREFI': 2457000, 'TIMEDEL': 600/86400}.items():
                table.header[key] = value
            fits.HDUList([primary, table, fits.ImageHDU(np.ones((2, 2)))]).writeto(path)
            self.inputs.append({'sha256': exporter.sha(path), 'product': {'dataURL': 'mast:HLSP/tess-spoc/' + name},
                                'metadata': {'sha256': exporter.sha(path), 'sector': sector, 'pipeline': 'TESS-SPOC'}})
        np.savez(self.prepared / 'input-curves.npz', rows=np.ones((4, 5)))
        metadata = {'tic': '123', 'partition': 'tuning', 'inputs': self.inputs,
                    'arrays_sha256': exporter.sha(self.prepared / 'input-curves.npz')}
        exporter.save(self.prepared / 'input-curves.json', metadata)
        self.manifest = self.root / 'manifest.json'
        exporter.save(self.manifest, {'tic': '123', 'partition': 'tuning', 'options': {'mask_known': False},
                                     'extractions': [{'name': 'TESS-SPOC', 'prepared': str(self.prepared)}]})
        self.records = {
            'a': {'state': 'complete', 'profile': 'one-day', 'extraction': 'TESS-SPOC', 'sectors': [1],
                  'result': {'candidates': [candidate(), candidate(2, None), candidate(3, 100)],
                    'timing_fits': [{'original_rank': 1, 'fit': {**candidate(), 'depth_ppm': 600}},
                                   {'original_rank': 2, 'fit': {**candidate(2), 'depth_ppm': 700}},
                                   {'original_rank': 3, 'fit': {'error': 'Fit did not converge'}}],
                    'transit_template_search': {'state': 'partial', 'error': 'Second iteration failed',
                                               'candidates': [candidate()]}}},
            'b': {'state': 'complete', 'profile': 'one-day', 'extraction': 'TESS-SPOC', 'sectors': [1, 2],
                  'result': {'candidates': [candidate()]}},
            'c': {'state': 'complete', 'profile': 'one-day', 'extraction': 'TESS-SPOC', 'sectors': [99],
                  'result': {'candidates': [candidate()]}},
            'd': {'state': 'failed', 'profile': 'quarter-day', 'extraction': 'TESS-SPOC', 'sectors': [1],
                  'error': 'Unsupported trend'},
        }
        self.publish()

    def publish(self):
        index = {}
        for identity, record in self.records.items():
            path = self.search / 'methods' / (identity + '.json')
            exporter.save(path, record)
            index[identity] = {'sha256': exporter.sha(path)}
        exporter.save(self.search / 'index.json', index)
        exporter.save(self.search / 'settings.json', {'partition': 'tuning',
            'manifest_sha256': exporter.sha(self.manifest), 'inputs': {'TESS-SPOC': {
                'metadata_sha256': exporter.sha(self.prepared / 'input-curves.json'),
                'arrays_sha256': exporter.sha(self.prepared / 'input-curves.npz')}}})
        exporter.save(self.search / 'complete.json', {'index_sha256': exporter.sha(self.search / 'index.json'),
                                                    'settings_sha256': exporter.sha(self.search / 'settings.json')})

    def export(self):
        return exporter.export(self.search, self.manifest, self.fits, self.root / 'export')

    def make_partial(self, state='timeout', tic='123'):
        (self.search / 'complete.json').unlink(missing_ok=True)
        (self.search / '.lock').touch()
        path = self.search.parent / 'outcome.json'
        exporter.save(path, {'tic': tic, 'state': state})
        return path

    def test_whole_variants_and_exact_campaigns_survive_without_labels(self):
        plan, readiness = self.export()
        self.assertEqual(plan['hypothesis_counts'], {'pending': 5, 'unassessable_input': 2,
                                                   'unsupported': 1, 'unsupported_source_products': 1})
        self.assertEqual([m['state'] for m in plan['methods']], ['complete', 'complete', 'complete', 'failed'])
        self.assertEqual(plan['methods'][0]['template_search']['state'], 'partial')
        manifests = {tuple(g['sectors']): exporter.read(g['manifest']) for g in plan['groups']}
        one = manifests[(1,)]
        by_id = {x['id']: x for x in one['candidates']}
        self.assertEqual(by_id['a:bls:1:original']['depth_ppm'], 400)
        self.assertEqual(by_id['a:bls:1:fitted']['depth_ppm'], 600)
        self.assertEqual(by_id['a:bls:2:fitted']['depth_ppm'], 700)
        self.assertIn('a:tls:1:original', by_id)
        self.assertEqual(len(one['unassessable_hypotheses']), 2)
        self.assertEqual(len(manifests[(1, 2)]['lightcurves']), 2)
        self.assertEqual(len(one['lightcurves']), 1)
        self.assertEqual([x['state'] for x in readiness['groups']].count('ready'), 2)
        self.assertEqual(self.export(), (plan, readiness))

    def test_vetting_labels_do_not_select_or_modify_measurements(self):
        original = self.records['a']
        altered = copy.deepcopy(original)
        for c in altered['result']['candidates']:
            c['vetting'] = {'status': 'clear'}
            c['matches'] = [{'classification': 'confirmed planet'}]
        self.assertEqual(list(exporter.measured_variants(original, 'a', 'digest')),
                         list(exporter.measured_variants(altered, 'a', 'digest')))

    def test_missing_photons_are_explicit_and_do_not_change_plan(self):
        plan, _ = self.export()
        path = next(self.fits.glob('*s0001*'))
        saved = path.read_bytes()
        path.unlink()
        missing_plan, readiness = self.export()
        self.assertEqual(missing_plan, plan)
        self.assertEqual(sum(x['state'] == 'missing_lightcurves' for x in readiness['groups']), 2)
        path.write_bytes(saved)
        self.assertEqual(self.export()[0], plan)
        path.write_bytes(saved + b'changed')
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            self.export()

    def test_changed_search_or_photons_cannot_be_exported(self):
        path = self.search / 'methods/a.json'
        original = path.read_bytes()
        path.write_bytes(original + b' ')
        with self.assertRaisesRegex(ValueError, 'Changed search method'):
            self.export()
        path.write_bytes(original)
        (self.prepared / 'input-curves.npz').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'Changed prepared observations'):
            self.export()

    def test_duplicate_fit_or_unknown_sector_is_rejected(self):
        self.records['a']['result']['timing_fits'].append(self.records['a']['result']['timing_fits'][0])
        self.publish()
        with self.assertRaisesRegex(ValueError, 'Invalid fitted candidate'):
            self.export()
        self.records['a']['result']['timing_fits'].pop()
        self.records['a']['sectors'] = [55]
        self.publish()
        with self.assertRaisesRegex(ValueError, 'lacks original source'):
            self.export()

    def test_terminal_partial_preserves_every_published_measurement(self):
        complete, complete_groups = exporter.build(self.search, self.manifest, self.fits)
        outcome = self.make_partial()
        plan, groups = exporter.build(self.search, self.manifest, self.fits, terminal_outcome=outcome)
        self.assertIsNone(plan['source']['complete_sha256'])
        self.assertEqual(plan['source']['search_state'], 'partial')
        self.assertEqual(plan['source']['published_methods'], 4)
        self.assertEqual(plan['source']['terminal_outcome_sha256'], exporter.sha(outcome))
        self.assertEqual(plan['methods'], complete['methods'])
        self.assertEqual(plan['hypothesis_counts'], complete['hypothesis_counts'])
        for identity, group in groups.items():
            self.assertEqual({k: v for k, v in group.items() if k != 'source'},
                             {k: v for k, v in complete_groups[identity].items() if k != 'source'})
        self.assertFalse((self.search / 'complete.json').exists())

    def test_partial_requires_terminal_receipt_for_the_same_search_and_target(self):
        outcome = self.make_partial()
        with self.assertRaisesRegex(ValueError, 'explicit terminal outcome'):
            self.export()
        for state, tic in [('running', '123'), ('complete', '123'), ('timeout', '456')]:
            self.make_partial(state, tic)
            with self.subTest(state=state, tic=tic), self.assertRaises(ValueError):
                exporter.build(self.search, self.manifest, self.fits, terminal_outcome=outcome)
        other = self.root / 'other.json'
        exporter.save(other, {'tic': '123', 'state': 'timeout'})
        with self.assertRaisesRegex(ValueError, 'this search directory'):
            exporter.build(self.search, self.manifest, self.fits, terminal_outcome=other)

    def test_partial_rejects_live_writer_and_completed_source(self):
        outcome = self.make_partial()
        with (self.search / '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, 'writer is still active'):
                exporter.build(self.search, self.manifest, self.fits, terminal_outcome=outcome)
        self.publish()
        with self.assertRaisesRegex(ValueError, 'must not be exported as partial'):
            exporter.build(self.search, self.manifest, self.fits, terminal_outcome=outcome)

    def test_partial_rejects_evidence_changed_during_export(self):
        outcome = self.make_partial()
        original = exporter.measured_variants

        def changing(*args, **kwargs):
            yield from original(*args, **kwargs)
            exporter.save(outcome, {'tic': '123', 'state': 'failed'})

        with patch.object(exporter, 'measured_variants', changing):
            with self.assertRaisesRegex(ValueError, 'changed during export'):
                exporter.build(self.search, self.manifest, self.fits, terminal_outcome=outcome)


if __name__ == '__main__':
    unittest.main()
