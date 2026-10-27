import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch
from uuid import uuid4
import zipfile
import io

import numpy as np
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app.discovery import catalog_candidates as catalog, investigations as inv, survey, ledger
from app.discovery.api import router
from app.discovery.archive import ArchiveError, atomic_json
from app.discovery.investigation_science import run, summarize
from app.discovery.manager import DiscoveryManager

def setUpModule():
    # Archive checks reach Gaia, VizieR, ZTF and LCO; test_archive_checks covers them.
    global _archive_checks
    _archive_checks = patch('app.discovery.investigation_science.archive_checks', return_value={'rows': []})
    _archive_checks.start()


def tearDownModule():
    _archive_checks.stop()


def row(**changes):
    return {'toi': '7094.01', 'toipfx': 7094, 'tid': 452864692, 'tfopwg_disp': 'PC',
            'ra': 338.635274, 'dec': 53.61087, 'pl_orbper': 2.1125062, 'pl_orbpererr1': 3.8e-6, 'pl_orbpererr2': -3.8e-6,
            'pl_tranmid': 2460422.037504, 'pl_tranmiderr1': .001362, 'pl_tranmiderr2': -.001362,
            'pl_trandurh': 1.228, 'pl_trandurherr1': .186, 'pl_trandurherr2': -.186, 'pl_trandep': 5858., **changes}


class CatalogCandidateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict('os.environ', {'EXOPLANET_WORLD_WORK_ROOT': self.tmp.name})
        env.start(); self.addCleanup(env.stop)
        self.rows = [row()]
        snapshot = patch('app.discovery.catalog_candidates.catalog_snapshot', side_effect=lambda *a: {
            'status': 'checked', 'rows': copy.deepcopy(self.rows), 'checked_at': 1700000000})
        snapshot.start(); self.addCleanup(snapshot.stop)
        self.manager = DiscoveryManager()
        self.owner, self.other = str(uuid4()), str(uuid4())
        def auth(authorization: str = Header(default='')):
            if authorization != 'Bearer test':
                raise HTTPException(401)
        app = FastAPI(); app.include_router(router(self.manager, auth))
        self.client = TestClient(app, headers={'Authorization': 'Bearer test'})

    def url(self, path, owner=None):
        return f'/discovery/{owner or self.owner}/{path}'

    def create(self):
        return inv.create_catalog(self.manager, self.owner, 'TOI-7094.01')

    def test_exact_identity_limits_and_uncertainties(self):
        candidate = catalog.candidates('toi_7094.01')[0]
        self.assertEqual(candidate['tic'], '452864692')
        self.assertEqual(candidate['epoch_bjd_tdb'], 2460422.037504)
        self.assertEqual(candidate['period_error_days'], 3.8e-6)
        self.assertEqual(candidate['missing'], [])
        self.assertIn('row_sha256', candidate['provenance'])
        self.assertEqual(catalog.candidates('452864692')[0]['name'], 'TOI-7094.01')
        self.rows[0].update(pl_orbperlim=1, pl_tranmid=None, pl_trandurh=None)
        candidate = catalog.candidates('TOI-7094.01')[0]
        self.assertEqual(set(candidate['missing']), {'period_days', 'epoch_bjd_tdb', 'duration_hours'})

    def test_no_guess_for_unknown_wrong_duplicate_or_rejected_identity(self):
        for rows in [[row(toi='7094.02')], [row(), row()], [row(tfopwg_disp='FP')], []]:
            self.rows = rows
            with self.assertRaises((ValueError, ArchiveError)):
                catalog.candidates('TOI-7094.01')
        for value in ['../secret', "TOI-1.01' or 1=1", 'https://example.test', 'TIC100 (TOI7094.01)']:
            with self.assertRaises((ValueError, ArchiveError)):
                catalog.candidates(value)

    def test_host_with_multiple_candidates_requires_an_explicit_choice(self):
        self.rows = [row(), row(toi='7094.02')]
        result = self.client.get(self.url('candidate-targets?name=TOI-7094'))
        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(result.json()['candidates']), 2)
        self.assertNotIn('provenance', result.json()['candidates'][0])
        self.assertEqual(self.client.post(self.url('investigations/candidates'), json={'name': 'TOI-7094'}).status_code, 422)
        self.assertEqual(inv.listing(self.manager, self.owner)['items'], [])

    def test_concurrent_clicks_are_idempotent_and_account_private(self):
        with ThreadPoolExecutor(4) as pool:
            items = list(pool.map(lambda _: self.create(), range(4)))
        self.assertEqual(len({r['id'] for r in items}), 1)
        self.assertEqual(len(inv.listing(self.manager, self.owner)['items']), 1)
        self.assertEqual(inv.listing(self.manager, self.other)['items'], [])
        self.assertEqual(self.client.get(self.url('investigations/' + items[0]['id'], self.other)).status_code, 404)
        second = inv.create_catalog(self.manager, self.other, 'TOI-7094.01')
        self.assertNotEqual(second['id'], items[0]['id'])
        self.assertEqual(self.manager.all_jobs(), [])

    def test_routes_require_access_and_reject_client_scientific_values(self):
        for method, path, kwargs in [('get', 'candidate-targets?name=TOI-7094', {}), ('post', 'investigations/candidates', {'json': {'name': 'TOI-7094.01'}})]:
            self.assertEqual(getattr(self.client, method)(self.url(path), headers={'Authorization': ''}, **kwargs).status_code, 401)
        for body in [{'name': 'TOI-7094.01', 'period_days': 1}, {'name': 'TOI-7094.01', 'observation_id': 'bad'}]:
            self.assertEqual(self.client.post(self.url('investigations/candidates'), json=body).status_code, 422)

    def test_delete_stops_private_work_and_erases_reports_without_touching_observations(self):
        record = inv.create_catalog(self.manager, self.owner, 'TOI-7094.01', str(uuid4()))
        other = inv.create_catalog(self.manager, self.other, 'TOI-7094.01')
        survey.control(self.manager, self.owner, 'start'); inv.maintain(self.manager)
        record = inv.read(self.owner, record['id'])
        job_id = record['job_id']
        directory = self.manager.directory(self.owner, job_id)
        (directory / 'report.txt').write_text('Private evidence')
        original = Path(self.tmp.name) / 'original-observation.fits'; original.write_bytes(b'preserve')
        job = self.manager.read(self.owner, job_id); job['state'] = 'running'; atomic_json(directory / 'job.json', job)
        self.manager._pool = Mock()
        self.manager._pool.cancel.side_effect = lambda _: self.assertTrue(directory.exists())
        self.assertEqual(self.client.delete(self.url(f'investigations/{record["id"]}/data', self.other)).status_code, 404)
        self.assertEqual(self.client.delete(self.url(f'investigations/{record["id"]}/data'), headers={'Authorization': ''}).status_code, 401)
        response = self.client.delete(self.url(f'investigations/{record["id"]}/data'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['deleted'])
        self.manager._pool.cancel.assert_called_once_with(job_id)
        self.assertFalse(directory.exists())
        self.assertFalse(inv.path_for(self.owner, record['id']).exists())
        self.assertEqual(ledger.jobs(owner=self.owner), [])
        self.assertEqual(original.read_bytes(), b'preserve')
        self.assertTrue(inv.path_for(self.other, other['id']).exists())
        self.assertEqual(inv.create_catalog(self.manager, self.owner, 'TOI-7094.01')['history'], [])

    def test_finished_deletion_does_not_load_reports_or_cancel_completed_work(self):
        record = self.create()
        survey.control(self.manager, self.owner, 'start'); inv.maintain(self.manager)
        job_id = inv.read(self.owner, record['id'])['job_id']
        directory = self.manager.directory(self.owner, job_id)
        job = self.manager.read(self.owner, job_id)
        job['state'] = 'complete'
        atomic_json(directory / 'job.json', job)
        # Deletion must not need to parse an old or damaged scientific report.
        (directory / 'result-123.json').write_text('incomplete JSON')
        with patch.object(self.manager, 'status', side_effect=AssertionError('Detailed status loaded')), \
             patch.object(self.manager, 'cancel', side_effect=AssertionError('Finished work cancelled')), \
             patch('app.discovery.compression.restore', side_effect=AssertionError('Evidence expanded before deletion')):
            self.assertTrue(inv.delete_catalog(self.manager, self.owner, record['id'])['deleted'])
        self.assertFalse(directory.exists())
        self.assertFalse(inv.path_for(self.owner, record['id']).exists())

    def test_shared_evidence_is_not_permanently_deleted(self):
        from app.discovery.manager import SHARED_OWNER
        record = self.create()
        inv.path_for(self.owner, record['id']).unlink()
        record['shared'] = True
        atomic_json(inv.folder(SHARED_OWNER) / f'{record["id"]}.json', record)
        response = self.client.delete(self.url(f'investigations/{record["id"]}/data'))
        self.assertEqual(response.status_code, 422)
        self.assertTrue(inv.path_for(self.owner, record['id']).exists())
        self.assertEqual(self.client.delete(self.url(f'investigations/{record["id"]}')).status_code, 200)

    def test_interrupted_deletion_can_finish_and_never_requeues(self):
        record = self.create()
        survey.control(self.manager, self.owner, 'start'); inv.maintain(self.manager)
        with patch('shutil.rmtree', side_effect=PermissionError('fixture')):
            with self.assertRaises(PermissionError):
                inv.delete_catalog(self.manager, self.owner, record['id'])
        self.assertFalse(inv.maintain(self.manager))
        self.assertTrue(inv.read(self.owner, record['id'])['deleting'])
        with self.assertRaises(ValueError):
            inv.retry(self.manager, self.owner, record['id'])
        with self.assertRaises(ValueError):
            self.create()
        self.assertTrue(inv.delete_catalog(self.manager, self.owner, record['id'])['deleted'])

    def test_partial_deletion_survives_a_rebuilt_job_index(self):
        record = self.create()
        survey.control(self.manager, self.owner, 'start'); inv.maintain(self.manager)
        job_id = inv.read(self.owner, record['id'])['job_id']
        directory = self.manager.directory(self.owner, job_id)
        (directory / 'report.txt').write_text('Private report')
        def partial_cleanup(path):
            (path / 'job.json').unlink()
            raise PermissionError('Remaining report is locked')
        with patch('shutil.rmtree', side_effect=partial_cleanup):
            with self.assertRaises(PermissionError):
                inv.delete_catalog(self.manager, self.owner, record['id'])
        ledger.forget_job(job_id)  # The supervisor no longer sees this incomplete directory.
        self.assertEqual(ledger.jobs(owner=self.owner), [])
        self.assertEqual(inv.read(self.owner, record['id'])['deletion_jobs'], [job_id])
        self.assertTrue(inv.delete_catalog(self.manager, self.owner, record['id'])['deleted'])
        self.assertFalse(directory.exists())

    def test_queue_uses_an_explicit_catalog_source_without_a_fake_discovery(self):
        record = self.create()
        self.assertFalse(inv.maintain(self.manager))
        survey.control(self.manager, self.owner, 'start')
        self.assertTrue(inv.maintain(self.manager))
        record = inv.read(self.owner, record['id'])
        job = self.manager.read(self.owner, record['job_id'])
        self.assertEqual(job['operation'], 'investigate')
        self.assertEqual(job['source_type'], 'catalog')
        self.assertIsNone(job['source_job'])
        self.assertEqual(len(self.manager.all_jobs()), 1)
        self.assertNotEqual(ledger.request_key(job), ledger.request_key({**job, 'investigation_id': str(uuid4())}))

    def test_missing_tess_data_creates_an_exportable_partial_report(self):
        record = self.create()
        survey.control(self.manager, self.owner, 'start'); inv.maintain(self.manager)
        job = self.manager.read(self.owner, inv.read(self.owner, record['id'])['job_id'])
        directory = self.manager.directory(self.owner, job['id'])
        with patch('app.discovery.archive.known_signals', return_value={'signals': [], 'checks': [{'source': 'TOI', 'status': 'checked'}]}), \
             patch('app.discovery.archive.star_details', return_value={}), patch('app.discovery.archive.host_products', return_value=[]), \
             patch('app.discovery.investigation_science.source_check') as source:
            run(directory, job, lambda *a: None)
        source.assert_not_called()
        report = json.loads((directory / 'investigation.json').read_text())
        self.assertEqual(report['state'], 'needs_followup')
        self.assertFalse(report['planet_validated'])
        self.assertFalse(report['retryable'])
        self.assertIn('No public TESS', report['issue'])
        self.assertEqual(hashlib.sha256((directory / 'catalog-candidate.json').read_bytes()).hexdigest(), report['source_sha256'])
        self.assertFalse((directory / 'curve-452864692.npz').exists())
        job.update(state='complete'); atomic_json(directory / 'job.json', job)
        response = self.client.get(self.url(f'jobs/{job["id"]}/export'))
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
            self.assertIn('catalog-candidate.json', bundle.namelist())
            self.assertIn('investigation.json', bundle.namelist())
            self.assertIn("if not Path(f'TIC-{tic}.csv').exists():", bundle.read('replot.py').decode())
            export = Path(self.tmp.name) / 'export'; export.mkdir()
            bundle.extractall(export)
        # A recipient needs no application installation to open a no-data report.
        subprocess.run([sys.executable, '-I', 'replot.py'], cwd=export, check=True, capture_output=True)

    def test_published_timing_error_is_propagated_and_unknown_is_not_zero(self):
        seed = catalog.candidates('TOI-7094.01')[0]
        curves = [{'time': np.array([3400., 3500.]), 'metadata': {'sector': 83}}]
        assessment = catalog.timing_assessment(seed, curves)
        self.assertEqual(assessment['status'], 'clear')
        self.assertGreater(assessment['sectors'][0]['one_sigma_minutes'], seed['epoch_error_days'] * 1440)
        seed['period_error_days'] = None
        self.assertEqual(catalog.timing_assessment(seed, curves)['status'], 'not_evaluated')
        seed['period_error_days'] = .5
        self.assertEqual(catalog.timing_assessment(seed, curves)['status'], 'not_evaluated')

    def test_without_published_uncertainties_the_transit_times_are_measured(self):
        seed = {'source': 'TCE', 'period_days': 3., 'epoch_bjd_tdb': 2459000.5, 'duration_hours': 3.,
                'period_error_days': None, 'epoch_error_days': None}
        curves = [{'time': np.array([1990., 2010.]), 'metadata': {'sector': 30}}, {'time': np.array([2990., 3010.]), 'metadata': {'sector': 70}}]
        fit = {'status': 'refined', 'best': {'period_days': 3., 'epoch_btjd': 2000.5 + 300, 'period_error_days': 2e-6, 'epoch_error_days': 1e-4}}
        clear = catalog.timing_assessment(seed, curves, fit)
        self.assertEqual(clear['status'], 'clear')
        self.assertEqual('Timing matches the measured fit (P = 3.000000 ± 0.000002 d).', clear['finding'])
        alias = catalog.timing_assessment(seed, curves, {'status': 'refined', 'best': {**fit['best'], 'period_days': 1.5}})
        self.assertEqual(alias['status'], 'not_evaluated')
        self.assertEqual(alias['alternate_period_days'], 1.5)
        self.assertIn('event identity remains unresolved', alias['finding'])
        drift = {'status': 'refined', 'best': {**fit['best'], 'period_days': 3.0003}}
        concern = catalog.timing_assessment(seed, curves, drift)
        self.assertEqual(concern['status'], 'concern')
        self.assertEqual('Timing off by up to 1.7 h; depths may be too shallow.', concern['finding'])
        # Sector 70: the published transit at BTJD 2999.5 against the fit's 233rd cycle from 2300.5.
        self.assertAlmostEqual(concern['sectors'][1]['offset_minutes'], (2999.5 - (2300.5 + 233 * 3.0003)) * 1440, places=3)
        ambiguous = catalog.timing_assessment(seed, curves, {'status': 'ambiguous'})
        self.assertEqual((ambiguous['status'], ambiguous['finding']),
                         ('not_evaluated', 'No usable timing errors; period ambiguous.'))
        self.assertEqual(catalog.timing_assessment(seed, curves)['finding'], 'Timing uncertainties unavailable.')

    def test_the_timing_fit_uses_each_loaded_sector(self):
        curves = [{'time': np.linspace(0, 27, 100) + offset, 'flux': np.ones(100), 'error': np.full(100, .001), 'sector': np.full(100, sector),
                   'metadata': {'sector': sector}} for offset, sector in ((0, 1), (700, 28))]
        with patch('app.discovery.joint.refine', return_value={'rank': 1, 'status': 'refined', 'best': {'period_days': 3.}}) as refine:
            fit = catalog.ephemeris_fit(curves, {'period_days': 3., 'epoch_btjd': 1.5, 'duration_hours': 2.})
        sectors, seed, span = refine.call_args.args
        self.assertEqual([c['sector'] for c in sectors], [1, 28])
        self.assertEqual((seed['period_days'], seed['matches'], round(span)), (3., [], 27))
        self.assertEqual((fit['status'], fit['policy']), ('refined', 'joint-ephemeris-4'))
        with patch('app.discovery.joint.refine', side_effect=ValueError('No usable cadences')):
            self.assertEqual(catalog.ephemeris_fit(curves, {'period_days': 3., 'epoch_btjd': 1.5, 'duration_hours': 2.})['status'], 'unavailable')

    def test_period_match_to_another_planet_cannot_confirm_the_selected_candidate(self):
        seed = catalog.candidates('TOI-7094.01')[0]
        signal = {'matches': [{'source': 'Confirmed', 'name': 'Unrelated b'}]}
        result = {'candidate_source': seed, 'known': {'signals': [{'source': 'TOI', 'name': 'TOI 7094.01', 'disposition': 'PC'}]}}
        catalog.retain_identity(result, signal)
        self.assertEqual(signal['matches'][0]['disposition'], 'PC')
        self.assertEqual(signal['period_matches'][0]['source'], 'Confirmed')

    def test_missing_catalog_is_an_outage_not_no_candidates(self):
        with patch('app.discovery.catalog_candidates.catalog_snapshot', return_value={'status': 'stale', 'rows': [row()]}):
            self.assertEqual(self.client.get(self.url('candidate-targets?name=TOI-7094')).status_code, 502)

    def test_missing_ephemeris_is_a_partial_report_and_does_not_download_images(self):
        self.rows[0].update(pl_orbper=None)
        record = self.create()
        survey.control(self.manager, self.owner, 'start'); inv.maintain(self.manager)
        job = self.manager.read(self.owner, inv.read(self.owner, record['id'])['job_id'])
        directory = self.manager.directory(self.owner, job['id'])
        with patch('app.discovery.archive.known_signals', return_value={'signals': [], 'checks': []}), \
             patch('app.discovery.archive.star_details', return_value={}), patch('app.discovery.archive.host_products', return_value=[{'sequence_number': 83}]), \
             patch('app.discovery.archive.download_product') as download:
            run(directory, job, lambda *a: None)
        download.assert_not_called()
        report = json.loads((directory / 'investigation.json').read_text())
        self.assertIn('Published transit timing is incomplete', report['issue'])
        self.assertEqual(report['state'], 'needs_followup')
        self.assertFalse(report['retryable'])

    def test_transient_archive_outage_stays_retryable(self):
        seed = catalog.candidates('TOI-7094.01')[0]
        directory = Path(self.tmp.name) / 'test'; directory.mkdir()
        with patch('app.discovery.archive.known_signals', return_value={'signals': [], 'checks': []}), \
             patch('app.discovery.archive.star_details', return_value={}), patch('app.discovery.archive.host_products', side_effect=ArchiveError('MAST temporarily unavailable')):
            result = catalog.prepare(directory, {'catalog_candidate': seed, 'source_hash': 'fixture'}, lambda *a: None)
        self.assertTrue(result['input_retryable'])
        self.assertEqual(result['candidate_input_issue'], 'MAST temporarily unavailable')

    def test_candidate_recent_sectors_use_dates_instead_of_special_sector_number(self):
        self.rows[0]['pl_orbper'] = None
        seed = catalog.candidates('TOI-7094.01')[0]
        directory = Path(self.tmp.name) / 'chronology'; directory.mkdir()
        products = [{'sequence_number': 100, 't_max': 61090}, {'sequence_number': 101, 't_max': 61120},
                    {'sequence_number': 1751, 't_max': 61062}]
        with patch('app.discovery.archive.known_signals', return_value={'signals': [], 'checks': []}), \
             patch('app.discovery.archive.star_details', return_value={}), \
             patch('app.discovery.archive.host_products', return_value=products), \
             patch('app.discovery.archive.download_product') as download:
            result = catalog.prepare(directory, {'catalog_candidate': seed, 'source_hash': 'fixture'}, lambda *a: None)
        self.assertEqual(result['available_sectors'], [100, 101, 1751])
        self.assertEqual(result['unexamined_sectors'], [1751])
        download.assert_not_called()

    def test_partial_downloads_retry_and_do_not_reuse_incomplete_source_checks(self):
        record = self.create()
        survey.control(self.manager, self.owner, 'start'); inv.maintain(self.manager)
        job = self.manager.read(self.owner, inv.read(self.owner, record['id'])['job_id'])
        directory = self.manager.directory(self.owner, job['id'])
        t = np.linspace(3400, 3426, 1000)
        curve = {key: np.ones(len(t)) for key in ('flux', 'raw', 'error', 'sector')}
        curve.update(time=t, sector=np.full(len(t), 83), metadata={'sector': 83, 'pipeline': 'QLP'})
        known = {'signals': [], 'checks': [{'source': 'TOI', 'status': 'checked'}]}
        with patch('app.discovery.archive.known_signals', return_value=known), patch('app.discovery.archive.star_details', return_value={}), \
             patch('app.discovery.archive.host_products', return_value=[{'sequence_number': 83}, {'sequence_number': 84}]), \
             patch('app.discovery.archive.download_product', return_value=Path('fixture.fits')), \
             patch('app.discovery.science.load_curve', side_effect=[curve, ArchiveError('sector unavailable')]), \
             patch('app.discovery.science.detrend', return_value=np.ones(len(t))), \
             patch('app.discovery.science.vet_signal', return_value={'vetting': {'status': 'clear'}}), \
             patch('app.discovery.reports.build_reports'):
            result = catalog.prepare(directory, job, lambda *a: None)
        pixels = {'status': 'clear', 'finding': 'Passed'}
        report = summarize(result, result['candidates'][0], pixels, {'status': 'not_evaluated'})
        self.assertEqual(report['state'], 'needs_followup')
        self.assertTrue(report['retryable'])
        self.assertIn('84', report['issue'])
        atomic_json(directory / 'result-452864692.json', result)
        atomic_json(directory / 'source-check.json', pixels)
        second = directory.parent / str(uuid4()); second.mkdir()
        fresh = copy.deepcopy(result); fresh['input_errors'] = []; fresh.pop('input_retryable', None)
        with patch('app.discovery.catalog_candidates.prepare', return_value=fresh) as prepare, \
             patch('app.discovery.investigation_science.refresh_catalogs'), patch('app.discovery.investigation_science.repair_flux'), \
             patch('app.discovery.investigation_science.source_check', return_value=pixels) as source:
            run(second, {**job, 'reuse_job': job['id']}, lambda *a: None)
        prepare.assert_called_once(); source.assert_called_once()

    def test_real_flux_checks_measure_fixed_timing_without_stellar_priors_or_search(self):
        record = self.create()
        survey.control(self.manager, self.owner, 'start'); inv.maintain(self.manager)
        job = self.manager.read(self.owner, inv.read(self.owner, record['id'])['job_id'])
        directory = self.manager.directory(self.owner, job['id'])
        seed = job['catalog_candidate']
        t = np.linspace(3400, 3426, 4000)
        phase = (t - (seed['epoch_bjd_tdb'] - 2457000) + seed['period_days'] / 2) % seed['period_days'] - seed['period_days'] / 2
        flux = 1 - .006 * (np.abs(phase) < seed['duration_hours'] / 48) + np.random.default_rng(123).normal(0, .0005, len(t))
        curve = {'time': t, 'flux': flux, 'raw': flux, 'error': np.full(len(t), .0005), 'sector': np.full(len(t), 83),
                 'metadata': {'sector': 83, 'pipeline': 'QLP', 'sha256': 'fixture'}}
        known = {'signals': [], 'checks': [{'source': 'TOI', 'status': 'checked'}]}
        progress = []
        def pixels(directory, result, candidate, publish):
            for value in (35, 45, 35, 45):
                publish(value, 'Source measurements', 'pixels')
            return {'status': 'unavailable', 'finding': 'Source images unavailable in fixture.'}
        with patch('app.discovery.archive.known_signals', return_value=known), patch('app.discovery.archive.star_details', return_value={}), \
             patch('app.discovery.archive.host_products', return_value=[{'sequence_number': 83}]), \
             patch('app.discovery.archive.download_product', return_value=Path('fixture.fits')), \
             patch('app.discovery.science.load_curve', return_value=curve), patch('app.discovery.science.search', side_effect=AssertionError('No blind search')), \
             patch('app.discovery.investigation_science.source_check', side_effect=pixels):
            run(directory, job, lambda percent, *a: progress.append(percent))
        self.assertEqual(progress, sorted(progress))
        result = json.loads((directory / 'result-452864692.json').read_text())
        measured = result['candidates'][0]
        self.assertEqual(measured['period_days'], seed['period_days'])
        self.assertAlmostEqual(measured['depth_ppm'], 6000, delta=500)
        self.assertEqual(measured['vetting']['status'], 'not_evaluated')
        self.assertEqual(set(measured['vetting']['missing_stellar']), {'teff', 'logg', 'radius', 'mass'})
        self.assertNotIn('stellar_inputs', measured['vetting'])
        self.assertEqual(result['catalog_timing']['status'], 'clear')
        self.assertTrue((directory / 'curve-452864692.npz').exists())
        self.assertTrue(measured['figures'])
        second = directory.parent / str(uuid4()); second.mkdir()
        with patch('app.discovery.catalog_candidates.prepare', side_effect=AssertionError('Retain measured cadences')), \
             patch('app.discovery.archive.known_signals', return_value=known), patch('app.discovery.archive.star_details', return_value={}), \
             patch('app.discovery.investigation_science.source_check', side_effect=pixels):
            run(second, {**job, 'reuse_job': job['id']}, lambda *a: None)
        self.assertEqual((second / 'curve-452864692.npz').read_bytes(), (directory / 'curve-452864692.npz').read_bytes())
        second_result = json.loads((second / 'result-452864692.json').read_text())
        self.assertEqual(second_result['candidates'][0]['period_days'], seed['period_days'])


if __name__ == '__main__':
    unittest.main()
