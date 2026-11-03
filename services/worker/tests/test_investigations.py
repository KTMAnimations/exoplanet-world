import copy
import hashlib
import io
import math
import json
from pathlib import Path
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch, MagicMock
from uuid import uuid4
import zipfile

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app.discovery import investigations as inv, survey
from app.discovery.api import router
from app.discovery.archive import ArchiveError, atomic_json
from app.discovery.investigation_science import INVESTIGATION_VERSION, SKIPPED, SOURCE_VERSION, SYSTEMATIC_PIXELS, pixel_checks, raven_applicability, refresh_catalogs, repair_flux, run, source_check, source_offset, source_plan, source_identity, summarize
from app.discovery.manager import DiscoveryManager, SHARED_OWNER
from app.discovery.limits import CapacityError

def setUpModule():
    # Archive checks reach Gaia, VizieR, ZTF and LCO; test_archive_checks covers them.
    global _archive_checks
    _archive_checks = patch('app.discovery.investigation_science.archive_checks', return_value={'rows': []})
    _archive_checks.start()


def tearDownModule():
    _archive_checks.stop()


class InvestigationTests(unittest.TestCase):
    def test_source_images_use_measured_deficits_instead_of_old_download_order(self):
        result = copy.deepcopy(self.result)
        result['products'] = [{'sector': 1, 'pipeline': 'SPOC'}, {'sector': 105, 'pipeline': 'SPOC'}]
        candidate = copy.deepcopy(self.candidate)
        candidate['sectors'] = [{'sector': 1, 'depth_ppm': 10, 'error_ppm': 100},
                                {'sector': 105, 'depth_ppm': 1000, 'error_ppm': 100}]
        self.assertEqual(source_plan(result, candidate)['sectors'], [105])
        first = source_identity(result, candidate)
        candidate['epoch_btjd'] += .01
        self.assertNotEqual(first, source_identity(result, candidate))
        candidate.pop('sectors')
        candidate['covariance_review'] = {'source_sectors': [105]}
        self.assertEqual(source_plan(result, candidate)['sectors'], [105])
        result['followup'] = {'sectors': [{'sector': 106, 'product': {'sector': 106, 'sha256': 'fresh'},
                                         'signals': [{'rank': candidate['rank'], 'stats': {'depth': [.002, .0001]}}]}]}
        self.assertEqual(source_plan(result, candidate)['sectors'], [106])
        measured_identity = source_identity(result, candidate)
        result['followup']['sectors'][0]['product']['sha256'] = 'changed'
        self.assertNotEqual(measured_identity, source_identity(result, candidate))

    def test_weak_sector_photometry_defers_uninformative_image_downloads(self):
        candidate = {**self.candidate, 'sectors': [{'sector': 1, 'depth_ppm': 100, 'error_ppm': 100}]}
        with patch('app.discovery.investigation_science.request_bytes') as download:
            result = source_check(Path(self.tmp.name), self.result, candidate, lambda *a: None)
        download.assert_not_called()
        self.assertEqual(result['status'], 'not_evaluated')
        self.assertEqual(result['selection']['sectors'], [])
        self.assertIn('more photometry', result['finding'])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict('os.environ', {'EXORELAY_WORK_ROOT': self.tmp.name})
        self.env.start()
        self.manager = DiscoveryManager()
        self.a, self.b = str(uuid4()), str(uuid4())
        def authorize(authorization: str = Header(default='')):
            if authorization != 'Bearer test':
                raise HTTPException(401)
        app = FastAPI(); app.include_router(router(self.manager, authorize))
        self.client = TestClient(app, headers={'Authorization': 'Bearer test'})
        self.candidate = {'rank': 1, 'period_days': 3., 'epoch_btjd': 1400., 'duration_hours': 2.,
                          'depth_ppm': 1000., 'transits': 4, 'matches': [], 'vetting': {'status': 'clear', 'checks': []}}
        self.result = {'tic': '123', 'star': {}, 'candidates': [self.candidate],
                       'known': {'checks': [{'source': 'TOI', 'status': 'checked'}]},
                       'products': [{'sector': 1, 'pipeline': 'TESS-SPOC', 'sha256': 'test'}]}

    def tearDown(self):
        self.env.stop(); self.tmp.cleanup()

    def seed(self, shared=True, result=None):
        owner = SHARED_OWNER if shared else self.a
        job = self.manager.create(owner, {'targets': ['123'], 'sectors': [1], 'source': 'auto', 'period_min': .5,
            'period_max': 15, 'trend_days': 2, 'mask_known': False, 'shared': shared, 'survey': True})
        folder = self.manager.directory(owner, job['id'])
        atomic_json(folder / 'result-123.json', result or self.result)
        (folder / 'curve-123.csv').write_text('time_btjd,flux\n1400,1\n')
        job.update(state='complete')
        atomic_json(folder / 'job.json', job)
        return job

    def url(self, owner=None, suffix=''):
        return f'/discovery/{owner or self.a}/investigations{suffix}'

    def test_same_signal_same_investigation_under_simultaneous_clicks(self):
        job = self.seed()
        with ThreadPoolExecutor(4) as pool:
            items = list(pool.map(lambda _: inv.create(self.manager, self.a, job['id'], '123', 1), range(4)))
        self.assertEqual(len({i['id'] for i in items}), 1)
        self.assertEqual(len(inv.listing(self.manager, self.b)['items']), 1)
        self.assertEqual(len(self.manager.all_jobs()), 1)

    def test_each_account_sees_its_own_requests_apart_from_the_rest(self):
        result = copy.deepcopy(self.result)
        result['candidates'].append({**self.candidate, 'rank': 2, 'period_days': 5.})
        shared = self.seed(result=result)
        inv.create(self.manager, self.b, shared['id'], '123', 1)       # another reviewer's request
        inv.create(self.manager, self.a, shared['id'], '123', 2)       # this account's request on shared work
        private = self.seed(shared=False)
        inv.create(self.manager, self.a, private['id'], '123', 1)      # this account's private search
        mine = inv.listing(self.manager, self.a, scope='mine')
        self.assertEqual(sorted((i['shared'], i['rank']) for i in mine['items']), [(False, 1), (True, 2)])
        self.assertEqual((mine['scopes'], mine['total']), ({'mine': 2, 'automatic': 1}, 2))
        rest = inv.listing(self.manager, self.a, scope='automatic')
        self.assertEqual([i['rank'] for i in rest['items']], [1])
        self.assertEqual(rest['counts']['active'], 1, 'State counts follow the chosen scope')
        self.assertEqual(inv.listing(self.manager, self.b, scope='mine')['scopes'], {'mine': 1, 'automatic': 1},
                         "Another account never sees this account's private search")
        self.assertEqual(len(inv.listing(self.manager, self.a)['items']), 3, 'No scope lists everything')
        self.assertEqual(self.client.get(self.url(suffix='?scope=mine')).json()['total'], 2)
        self.assertEqual(self.client.get(self.url(suffix='?scope=everyone')).status_code, 422)

    def test_private_sources_do_not_leak_through_listing_detail_or_creation(self):
        job = self.seed(shared=False)
        record = inv.create(self.manager, self.a, job['id'], '123', 1)
        self.assertEqual(inv.listing(self.manager, self.b)['items'], [])
        self.assertEqual(self.client.get(self.url(self.b, '/'+record['id'])).status_code, 404)
        self.assertEqual(self.client.post(self.url(self.b), json={'job_id': job['id'], 'tic': '123', 'rank': 1}).status_code, 404)
        for method, suffix in [('get', ''), ('get', '/'+record['id']), ('post', '/'+record['id']), ('delete', '/'+record['id']), ('put', '/'+record['id'])]:
            self.assertEqual(getattr(self.client, method)(self.url(suffix=suffix), headers={'Authorization': ''}).status_code, 401)
        self.assertEqual(self.client.delete(self.url(self.b, '/'+record['id'])).status_code, 404)
        self.assertEqual(self.client.put(self.url(self.b, '/'+record['id'])).status_code, 404)
        self.client.delete(self.url(suffix='/'+record['id']))
        with self.assertRaisesRegex(ValueError, 'must be retained'):
            self.manager.delete(self.a, job['id'])

    def test_removal_is_account_scoped_persistent_reversible_and_preserves_jobs(self):
        parent = self.seed()
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        survey.control(self.manager, self.a, 'start'); inv.maintain(self.manager)
        before = inv.path_for(self.a, record['id']).read_bytes()
        for _ in range(2):
            self.assertEqual(self.client.delete(self.url(suffix='/'+record['id'])).status_code, 200)
        self.assertEqual(inv.listing(self.manager, self.a)['items'], [])
        self.assertEqual(len(inv.listing(self.manager, self.b)['items']), 1)
        self.assertEqual(inv.path_for(self.a, record['id']).read_bytes(), before)
        self.assertEqual(len(self.manager.all_jobs()), 2)
        self.assertTrue(self.client.get(self.url(suffix='/'+record['id'])).json()['removed'])
        inv.create(self.manager, SHARED_OWNER, parent['id'], '123', 1, automatic=True)
        self.assertEqual(inv.listing(DiscoveryManager(), self.a)['items'], [])
        self.assertEqual(self.client.put(self.url(suffix='/'+record['id'])).status_code, 200)
        self.assertEqual(len(inv.listing(self.manager, self.a)['items']), 1)
        self.client.delete(self.url(suffix='/'+record['id']))
        restored = inv.create(self.manager, self.a, parent['id'], '123', 1)
        self.assertFalse(restored['removed'])
        self.assertEqual(len(self.manager.all_jobs()), 2)
        with self.assertRaisesRegex(ValueError, 'retained'):
            self.manager.delete(self.a, parent['id'])

    def test_automatic_promotion_excludes_concerns_and_known_planets_but_gathers_missing_catalogs(self):
        for edit in ('concern', 'confirmed', 'false_positive'):
            result = copy.deepcopy(self.result)
            if edit == 'concern': result['candidates'][0]['vetting']['status'] = 'concern'
            if edit == 'confirmed': result['candidates'][0]['matches'] = [{'source': 'Confirmed'}]
            if edit == 'false_positive': result['candidates'][0]['matches'] = [{'source': 'TOI', 'disposition': 'FP'}]
            self.assertFalse(inv.eligible(result, result['candidates'][0]))
        result = copy.deepcopy(self.result)
        result['known']['checks'] = []
        self.assertTrue(inv.eligible(result, result['candidates'][0]), 'Missing catalogs require investigation, not starvation')
        result['candidates'][0]['matches'] = [{'source': 'TOI', 'disposition': 'PC'}]
        self.assertTrue(inv.eligible(result, result['candidates'][0]))
        job = self.seed()
        inv.maintain(self.manager)
        records = inv.listing(self.manager, self.a)
        self.assertEqual(len(records['items']), 1)
        self.assertEqual(records['items'][0]['parent_job'], job['id'])
        self.assertEqual(len(self.manager.all_jobs()), 1)  # server paused
        survey.control(self.manager, self.a, 'start')
        self.assertTrue(inv.maintain(self.manager))
        self.assertEqual(len(self.manager.all_jobs()), 2)
        self.assertFalse(inv.maintain(self.manager))  # no duplicate or parallel work

    def test_export_preserves_original_and_scientific_report_and_private_attribution(self):
        parent = self.seed()
        original = (self.manager.directory(self.a, parent['id']) / 'result-123.json').read_bytes()
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        survey.control(self.manager, self.a, 'start'); inv.maintain(self.manager)
        record = inv.read(self.a, record['id'])
        job = self.manager.read(self.a, record['job_id'])
        folder = self.manager.directory(self.a, job['id'])
        with patch('app.discovery.investigation_science.source_check', return_value={'status': 'clear', 'finding': 'Centroid test passed'}), patch('app.discovery.investigation_science.refresh_catalogs'):
            run(folder, job, lambda *a: None)
        job.update(json.loads((folder / 'outcome.json').read_text()))
        atomic_json(folder / 'job.json', job)
        inv.maintain(self.manager)
        record = inv.read(self.a, record['id'])
        self.assertEqual(record['state'], 'ready')
        self.assertEqual(len(record['history']), 1)
        report = json.loads((folder / 'investigation.json').read_text())
        self.assertFalse(report['planet_validated'])
        self.assertEqual(report['validation']['status'], 'not_evaluated')
        self.assertEqual((self.manager.directory(self.a, parent['id']) / 'result-123.json').read_bytes(), original)
        for owner in (self.a, self.b):
            response = self.client.get(f'/discovery/{owner}/jobs/{job["id"]}/export')
            self.assertEqual(response.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                self.assertIn('investigation.json', archive.namelist())
                self.assertIn('report.txt', archive.namelist())
                self.assertIn('investigation-source/app/discovery/investigation_science.py', archive.namelist())
                self.assertEqual('your-contribution.json' in archive.namelist(), owner == self.a)
                self.assertNotIn(self.a, archive.read('search.json').decode())

    def test_failed_checks_retry_automatically_with_bounded_attempts(self):
        parent = self.seed(); survey.control(self.manager, self.a, 'start')
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        for attempt in range(3):
            inv.maintain(self.manager)
            record = inv.read(self.a, record['id'])
            job = self.manager.read(self.a, record['job_id']); job.update(state='failed')
            atomic_json(self.manager.directory(self.a, job['id']) / 'job.json', job)
            inv.maintain(self.manager)
            record = inv.read(self.a, record['id'])
            if attempt < 2:
                self.assertEqual(record['state'], 'queued')
                self.assertGreater(record['retry_at'], 0)
                record['retry_at'] = 0
                atomic_json(inv.path_for(self.a, record['id']), record)
        self.assertEqual(record['state'], 'needs_followup')
        self.assertEqual(len(record['history']), 3)
        self.assertEqual(record['attempts'], 3)

    def test_nonexistent_signal_and_invalid_payload_do_not_queue(self):
        job = self.seed()
        for body in ({'job_id': job['id'], 'tic': '../123', 'rank': 1}, {'job_id': job['id'], 'tic': '123', 'rank': 4}, {'job_id': job['id'], 'tic': '123', 'rank': 2}):
            self.assertEqual(self.client.post(self.url(), json=body).status_code, 422)
        self.assertEqual(inv.listing(self.manager, self.a)['items'], [])

    def test_new_followup_does_not_overwrite_or_duplicate_investigation(self):
        parent = self.seed()
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        later = self.seed()
        later['parent_job'] = parent['id']; later['operation'] = 'followup'
        folder = self.manager.directory(self.a, later['id'])
        atomic_json(folder/'job.json', later)
        updated = copy.deepcopy(self.result); updated['followup'] = {'status': 'measured'}
        atomic_json(folder/'result-123.json', updated)
        next_record = inv.create(self.manager, self.a, later['id'], '123', 1)
        self.assertEqual(record['id'], next_record['id'])
        self.assertEqual(next_record['source_job'], later['id'])

    def test_missing_source_or_probability_never_becomes_validated(self):
        for status in ('unavailable', 'not_evaluated', 'concern'):
            result = summarize(self.result, self.candidate, {'status': status, 'finding': 'Unresolved'}, {'status': 'not_evaluated', 'reason': 'Not run'})
            self.assertEqual(result['state'], 'needs_followup')
            self.assertFalse(result['planet_validated'])
            self.assertFalse(result['novelty_verified'])

    def test_raven_eligibility_does_not_confuse_spoc_short_cadence_or_new_sectors(self):
        self.assertEqual(raven_applicability(self.candidate, self.result['products'])['status'], 'not_evaluated')
        for products in ([{'sector': 1, 'pipeline': 'SPOC'}], [{'sector': 56, 'pipeline': 'TESS-SPOC'}], [{'sector': 1, 'pipeline': 'QLP'}]):
            self.assertEqual(raven_applicability(self.candidate, products)['status'], 'unsupported')
        for patch_candidate in ({'period_days': 17}, {'depth_ppm': 300}, {'depth_ppm': None}):
            self.assertEqual(raven_applicability({**self.candidate, **patch_candidate}, self.result['products'])['status'], 'unsupported')

    def test_confirmed_catalog_identification_closes_investigation_without_retries(self):
        candidate = {**self.candidate, 'matches': [{'source': 'Confirmed'}]}
        result = summarize(self.result, candidate, {'status': 'unavailable', 'finding': 'Unavailable'}, {'status': 'not_evaluated', 'reason': 'Not run'})
        self.assertEqual(result['state'], 'reported')
        self.assertFalse(result['retryable'])
        self.assertFalse(result['planet_validated'])  # Prior publication, not our validation.

    def test_retry_reuses_successful_source_evidence_and_keeps_previous_report_visible(self):
        parent = self.seed(); survey.control(self.manager, self.a, 'start')
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        inv.maintain(self.manager)
        record = inv.read(self.a, record['id'])
        first = self.manager.read(self.a, record['job_id'])
        first_dir = self.manager.directory(self.a, first['id'])
        def successful_source(directory, result, candidate, progress):
            return {'status': 'clear', 'finding': 'Passed', 'method_version': SOURCE_VERSION,
                    'input_sha256': source_identity(result, candidate)}
        with patch('app.discovery.investigation_science.refresh_catalogs'), patch('app.discovery.investigation_science.source_check', side_effect=successful_source):
            run(first_dir, first, lambda *a: None)
        report = json.loads((first_dir / 'investigation.json').read_text())
        report.update(retryable=True, state='needs_followup')
        atomic_json(first_dir / 'investigation.json', report)
        first.update(state='complete'); atomic_json(first_dir / 'job.json', first)
        inv.maintain(self.manager)
        pending = inv.public_record(self.manager, self.a, inv.read(self.a, record['id']), detail=True)
        self.assertEqual(pending['state'], 'queued')
        self.assertEqual(pending['evidence_job'], first['id'])
        self.assertIn('investigation', pending['job'])
        pending = inv.read(self.a, record['id']); pending['retry_at'] = 0
        atomic_json(inv.path_for(self.a, record['id']), pending)
        inv.maintain(self.manager)
        second = self.manager.read(self.a, inv.read(self.a, record['id'])['job_id'])
        self.assertEqual(second['reuse_job'], first['id'])
        with patch('app.discovery.investigation_science.refresh_catalogs'), patch('app.discovery.investigation_science.source_check', side_effect=AssertionError('Source must not rerun')) as source:
            run(self.manager.directory(self.a, second['id']), second, lambda *a: None)
        source.assert_not_called()

    def test_server_pause_prevents_a_private_investigation_starting(self):
        parent = self.seed(shared=False)
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        survey.control(self.manager, self.a, 'start'); inv.maintain(self.manager)
        job_id = inv.read(self.a, record['id'])['job_id']
        survey.control(self.manager, self.a, 'pause')
        with patch('app.discovery.manager.subprocess.Popen', side_effect=AssertionError('Paused work must not launch')):
            self.manager._run(self.manager.directory(self.a, job_id) / 'job.json')
        self.assertEqual(self.manager.read(self.a, job_id)['state'], 'queued')

    def test_survey_shows_investigation_activity_without_changing_cursor_or_leaking_private_work(self):
        parent = self.seed(shared=False)
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        survey.control(self.manager, self.a, 'start'); inv.maintain(self.manager)
        job_id = inv.read(self.a, record['id'])['job_id']
        before = survey.read(self.a)
        busy_lock = MagicMock()
        busy_lock.__enter__.side_effect = AssertionError('A status read must not wait for maintenance')
        with patch.object(self.manager, 'lock', busy_lock), patch.object(self.manager, 'assessment', wraps=self.manager.assessment) as assessment:
            state = self.client.get(f'/discovery/{self.a}/survey').json()
        assessment.assert_not_called()
        self.assertNotIn('owner', state['active_search'])
        self.assertNotIn('remote_execution', state['active_search'])
        self.assertEqual(state['active_search']['operation'], 'investigate')
        self.assertEqual(state['active_search']['investigation_id'], record['id'])
        self.assertEqual(state['active_job'], job_id)
        self.assertEqual(survey.read(self.a), before)
        other = self.client.get(f'/discovery/{self.b}/survey').json()
        self.assertNotIn('active_search', other)

    def test_source_hash_change_blocks_processing_of_different_evidence(self):
        parent = self.seed(); survey.control(self.manager, self.a, 'start')
        record = inv.create(self.manager, self.a, parent['id'], '123', 1); inv.maintain(self.manager)
        job_id = inv.read(self.a, record['id'])['job_id']
        job = self.manager.read(self.a, job_id)
        atomic_json(self.manager.directory(self.a, parent['id']) / 'result-123.json', {**self.result, 'unexpected_change': True})
        with self.assertRaisesRegex(ValueError, 'evidence changed'):
            run(self.manager.directory(self.a, job_id), job, lambda *a: None)

    def test_source_evidence_cannot_be_deleted_from_a_saved_investigation(self):
        parent = self.seed(shared=False)
        inv.create(self.manager, self.a, parent['id'], '123', 1)
        response = self.client.delete(f'/discovery/{self.a}/jobs/{parent["id"]}')
        self.assertEqual(response.status_code, 422)
        self.assertIn('saved investigation', response.json()['detail'])
        self.assertTrue((self.manager.directory(self.a, parent['id']) / 'result-123.json').is_file())

    def test_storage_pause_is_visible_and_does_not_consume_attempts(self):
        parent = self.seed(); survey.control(self.manager, self.a, 'start')
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        with patch.object(self.manager, 'create', side_effect=CapacityError('Full')):
            self.assertFalse(inv.maintain(self.manager))
        record = inv.read(self.a, record['id'])
        self.assertEqual(record['pause_reason'], 'storage')
        self.assertEqual(record['attempts'], 0)
        self.assertEqual(inv.public_record(self.manager, self.a, record)['wait_reason'], 'storage')
        record['retry_at'] = 0; atomic_json(inv.path_for(self.a, record['id']), record)
        self.assertNotEqual(inv.public_record(self.manager, self.a, record).get('wait_reason'), 'storage',
                            'A storage wait ends at its retry time')
        self.assertTrue(inv.maintain(self.manager))
        record = inv.read(self.a, record['id'])
        self.assertIsNone(record['pause_reason'])
        self.assertEqual(record['attempts'], 1)

    def test_a_full_details_queue_is_queueing_not_a_storage_fault(self):
        from app.discovery.retention import DetailsPending
        parent = self.seed(); survey.control(self.manager, self.a, 'start')
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        with patch.object(self.manager, 'create', side_effect=DetailsPending('The details queue is full. Try again shortly.')), \
                self.assertLogs(level='WARNING') as logs:
            self.assertFalse(inv.maintain(self.manager))
            saved = inv.read(self.a, record['id']); saved['retry_at'] = 0
            atomic_json(inv.path_for(self.a, record['id']), saved)
            self.assertFalse(inv.maintain(self.manager))
        self.assertEqual(len(logs.records), 1, 'Logged once per wait, not on every retry')
        record = inv.read(self.a, record['id'])
        self.assertEqual((record['pause_reason'], record['message'], record['attempts']), ('queue', 'Queued', 0))
        self.assertEqual(inv.public_record(self.manager, self.a, record)['wait_reason'], 'details',
                         'Shown as waiting for its search details, without a storage warning or support link')

    def test_archive_errors_caught_by_leo_remain_retryable(self):
        from leo_vetter import pixel
        from astroquery.mast import Catalogs
        from types import SimpleNamespace
        image_class = pixel.tessDiffImage.tessDiffImage
        original_prf = pixel.tessprfmodel.SimpleTessPRF
        def upstream_continue(*args, **kwargs):
            from app.discovery.tess_prf import CompleteGridTessPRF
            self.assertIs(pixel.tessprfmodel.SimpleTessPRF, CompleteGridTessPRF)
            try:
                image_class.make_ffi_difference_image(SimpleNamespace(ticData={'sector': 1}))
            except ValueError:
                pass  # LEO continues after this class of input failure.
            return None, [], [], []
        with patch.object(Catalogs._portal_api_connection, 'TIMEOUT', 123):
            with patch.object(image_class, 'make_ffi_difference_image', side_effect=ArchiveError('Archive unavailable')), patch.object(pixel, 'multisector_images', side_effect=upstream_continue):
                result = source_check(Path(self.tmp.name), {**self.result, 'star': {'ra': 12., 'dec': 10.}}, self.candidate, lambda *a: None)
            self.assertEqual(Catalogs._portal_api_connection.TIMEOUT, 123)  # Next job reuses this interpreter.
            self.assertIs(pixel.tessprfmodel.SimpleTessPRF, original_prf)
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(result['input_failures'], [{'sector': 1, 'reason': 'Archive unavailable'}])
        self.assertTrue(summarize(self.result, self.candidate, result, {'status': 'not_evaluated'})['retryable'])

    def test_listing_groups_states_and_shows_results_first(self):
        queued = inv.create(self.manager, self.a, self.seed()['id'], '123', 1)
        ready = inv.create(self.manager, self.a, self.seed(shared=False)['id'], '123', 1)
        stored = inv.read(self.a, ready['id']); stored['state'] = 'ready'
        atomic_json(inv.path_for(self.a, ready['id']), stored)
        listing = inv.listing(self.manager, self.a)
        self.assertEqual([item['id'] for item in listing['items']], [ready['id'], queued['id']])
        self.assertEqual((listing['counts'], listing['total']), ({'ready': 1, 'followup': 0, 'active': 1, 'known': 0}, 2))
        self.assertEqual([item['id'] for item in self.client.get(self.url(suffix='?group=active')).json()['items']], [queued['id']])
        self.assertEqual(self.client.get(self.url(suffix='?group=other')).status_code, 422)

    def test_oversized_cutouts_try_other_sectors_and_are_not_retried(self):
        from leo_vetter import pixel
        from types import SimpleNamespace
        image_class = pixel.tessDiffImage.tessDiffImage
        requested = []
        def upstream_continue(star, sectors, **kwargs):
            requested.append((list(sectors), kwargs.get('max_sectors')))
            for sector in sectors:
                try:
                    image_class.make_ffi_difference_image(SimpleNamespace(ticData={'sector': sector}))
                except ValueError:
                    pass
            return None, [], [], []
        result = {**self.result, 'star': {'ra': 12., 'dec': 10.},
                  'products': [{'sector': s, 'pipeline': 'SPOC', 'sha256': 'x'} for s in (98, 97, 70)]}
        with patch.object(image_class, 'make_ffi_difference_image', side_effect=ArchiveError('This archive product exceeds the discovery download budget.')), \
                patch.object(pixel, 'multisector_images', side_effect=upstream_continue):
            checked = source_check(Path(self.tmp.name), result, self.candidate, lambda *a: None)
        self.assertEqual(requested, [([98, 97, 70], 2)], 'Later sectors stand in for failed ones')
        self.assertEqual((checked['status'], checked['finding']), ('not_evaluated', 'Image cutouts too large to check.'))
        self.assertFalse(summarize(self.result, self.candidate, checked, {'status': 'not_evaluated'})['retryable'])

    def test_measured_cutouts_are_not_kept_and_their_hashes_are_recorded(self):
        from astropy.io import fits
        import numpy as np
        from leo_vetter import pixel
        from types import SimpleNamespace
        primary = fits.PrimaryHDU()
        primary.header['SECTOR'] = 97
        table = fits.BinTableHDU.from_columns([fits.Column(name='FLUX', format='441E', dim='(21,21)', array=np.zeros((2, 21, 21), dtype='f4'))])
        table.header['TIMESYS'] = 'TDB'
        cutout = io.BytesIO()
        fits.HDUList([primary, table]).writeto(cutout)
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.writestr('tess-s0097.fits', cutout.getvalue())
        folder = Path(self.tmp.name) / 'job'
        folder.mkdir()
        measured = []
        def upstream(star, sectors, save_dir, **kwargs):
            image = SimpleNamespace(outputDir=save_dir, ticName='tic123', ticData={'sector': 97})
            measured.extend(pixel.tessDiffImage.tessDiffImage.get_tess_cut(image))
            self.assertTrue(Path(measured[0]).exists(), 'Measured from a local copy')
            return None, [], [], []
        result = {**self.result, 'star': {'ra': 12., 'dec': 10.}, 'products': [{'sector': 97, 'pipeline': 'SPOC', 'sha256': 'x'}]}
        with patch('app.discovery.investigation_science.request_bytes', return_value=bundle.getvalue()), \
                patch.object(pixel, 'multisector_images', side_effect=upstream):
            checked = pixel_checks(folder, None, result, self.candidate, lambda *a: None)
        self.assertFalse(Path(measured[0]).exists())
        [download] = checked['downloads']
        self.assertEqual((download['retained'], download['bytes'], download['fits_sha256'], download['query']['sector']),
                         (False, len(cutout.getvalue()), hashlib.sha256(cutout.getvalue()).hexdigest(), 97))

    def test_source_position_uncertainty_matches_repeated_noisy_fits(self):
        import numpy as np
        from transitDiffImage import transitCentroids
        class GaussianPRF:
            def evaluate(self, x, y):
                columns, rows = np.meshgrid(np.arange(21) + .5, np.arange(21) + .5)
                return np.exp(-((columns - x) ** 2 + (rows - y) ** 2) / 2.88) / (2.88 * math.pi)
        prf = GaussianPRF()
        catalogue = {'dCol': 0, 'dRow': 0, 'ticColPix': [10.], 'ticRowPix': [10.], 'correctedRa': [100.], 'correctedDec': [0.]}
        truth = transitCentroids.render_prf(prf, [10.3, 9.6, 2000., 0.], catalogue)
        noise = np.full(truth.shape, 20.)
        rng = np.random.default_rng(7)
        fitted = np.array([transitCentroids.tess_PRF_centroid(prf, [0, 21, 0, 21], truth + rng.normal(0, noise), catalogue)[0][:2]
                           for _ in range(120)])
        def sky(sector, camera, ccd, column, row):  # 21″ pixels on the equator
            return 100 + (column - 10.) * 21 / 3600, (row - 10.) * 21 / 3600
        with patch('transitDiffImage.tessDiffImage.pix_to_ra_dec', side_effect=sky):
            fit = transitCentroids.tess_PRF_centroid(prf, [0, 21, 0, 21], truth, catalogue)[0]
            offset = source_offset(prf, fit, {'sector': 1, 'cam': 1, 'ccd': 1, 'quality': .9},
                                   {'diffImage': truth, 'diffImageSigma': noise}, catalogue, 1500.)
        self.assertAlmostEqual(offset['east_arcsec'], .3 * 21, delta=.2)
        self.assertAlmostEqual(offset['north_arcsec'], -.4 * 21, delta=.2)
        scatter = 21 * math.sqrt(np.linalg.eigvalsh(np.cov(fitted.T)).max())
        self.assertAlmostEqual(offset['propagated_arcsec'], scatter, delta=.2 * scatter)
        self.assertAlmostEqual(offset['sigma_arcsec'], math.hypot(offset['propagated_arcsec'], SYSTEMATIC_PIXELS * 21), places=6)

    def test_a_failed_transit_check_skips_the_image_and_archive_checks(self):
        result = copy.deepcopy(self.result)
        result['candidates'][0]['vetting'] = {'status': 'concern', 'checks': [{'test': 'weak', 'status': 'concern', 'description': 'signal too weak'}]}
        parent = self.seed(result=result)
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        survey.control(self.manager, self.a, 'start'); inv.maintain(self.manager)
        job = self.manager.read(self.a, inv.read(self.a, record['id'])['job_id'])
        folder = self.manager.directory(self.a, job['id'])
        with patch('app.discovery.investigation_science.source_check') as source, \
                patch('app.discovery.investigation_science.archive_checks') as archive, \
                patch('app.discovery.investigation_science.refresh_catalogs'):
            run(folder, job, lambda *a: None)
        source.assert_not_called()
        archive.assert_not_called()
        report = json.loads((folder / 'investigation.json').read_text())
        self.assertEqual(next(c for c in report['checks'] if c['key'] == 'pixels')['finding'], SKIPPED)
        self.assertEqual((report['science_state'], report['retryable']), ('flagged', False))

    def test_retry_wait_and_worker_wait_are_distinct_without_mutating_record(self):
        import time
        parent = self.seed()
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        record.update(retry_at=time.time() + 3600, message='CTOI catalog unavailable.')
        self.manager.current = (SHARED_OWNER, parent['id'])
        public = inv.public_record(self.manager, self.a, record)
        self.assertEqual(public['wait_reason'], 'retry')
        self.assertEqual(public['message'], 'CTOI catalog unavailable.')
        self.assertNotIn('wait_reason', record)
        record['retry_at'] = 0
        self.assertEqual(inv.public_record(self.manager, self.a, record)['wait_reason'], 'worker')
        self.manager.blocked_by_observations = True
        self.assertEqual(inv.public_record(self.manager, self.a, record)['wait_reason'], 'observations')

    def test_manual_retry_can_release_backoff_but_does_not_duplicate_active_work(self):
        import time
        parent = self.seed()
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        record.update(retry_at=time.time() + 3600, updated_at=time.time() - 61, attempts=1)
        atomic_json(inv.path_for(self.a, record['id']), record)
        retried = inv.retry(self.manager, self.a, record['id'])
        self.assertEqual(retried['retry_at'], 0)
        self.assertEqual(retried['attempts'], 0)
        survey.control(self.manager, self.a, 'start'); inv.maintain(self.manager)
        active = inv.read(self.a, record['id'])
        self.assertEqual(inv.retry(self.manager, self.a, record['id'])['job_id'], active['job_id'])
        self.assertEqual(len(self.manager.all_jobs()), 2)
        self.assertTrue(self.manager.read(self.a, active['job_id'])['refresh_catalogs'])

    def test_running_retry_retains_last_completed_report_with_current_progress(self):
        parent = self.seed(); survey.control(self.manager, self.a, 'start')
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        inv.maintain(self.manager)
        first = self.manager.read(self.a, inv.read(self.a, record['id'])['job_id'])
        first_dir = self.manager.directory(self.a, first['id'])
        report = {'state': 'needs_followup', 'retryable': True, 'issue': 'CTOI unavailable', 'checks': []}
        atomic_json(first_dir / 'investigation.json', report)
        atomic_json(first_dir / 'result-123.json', self.result)
        atomic_json(first_dir / 'job.json', {**first, 'state': 'complete'})
        inv.maintain(self.manager)
        waiting = inv.read(self.a, record['id']); waiting['retry_at'] = 0
        atomic_json(inv.path_for(self.a, record['id']), waiting)
        inv.maintain(self.manager)
        current = self.manager.read(self.a, inv.read(self.a, record['id'])['job_id'])
        atomic_json(self.manager.directory(self.a, current['id']) / 'job.json', {**current, 'state': 'running', 'progress': 20, 'message': 'Checking prior reports'})
        public = inv.public_record(self.manager, self.a, inv.read(self.a, record['id']), detail=True)
        self.assertEqual(public['state'], 'running')
        self.assertEqual(public['progress'], 20)
        self.assertEqual(public['evidence_job'], first['id'])
        self.assertEqual(public['job']['investigation'], report)

    def test_remote_maintenance_does_not_exhaust_science_attempt_limit(self):
        import time
        result = copy.deepcopy(self.result)
        deadline = time.time() + 7200
        result['known']['checks'] = [{'source': 'CTOI', 'status': 'unavailable', 'failure_kind': 'service',
                                      'retry_at': deadline, 'error': 'ExoFOP is under maintenance.'}]
        report = summarize(result, result['candidates'][0], {'status': 'clear', 'finding': 'Passed'}, {'status': 'not_evaluated'})
        self.assertEqual(report['retry_kind'], 'catalog')
        self.assertIn('maintenance', report['issue'])
        parent = self.seed(); survey.control(self.manager, self.a, 'start')
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        inv.maintain(self.manager)
        record = inv.read(self.a, record['id'])
        record['attempts'] = 3
        atomic_json(inv.path_for(self.a, record['id']), record)
        job = self.manager.read(self.a, record['job_id'])
        folder = self.manager.directory(self.a, job['id'])
        atomic_json(folder / 'investigation.json', report)
        atomic_json(folder / 'job.json', {**job, 'state': 'complete'})
        inv.maintain(self.manager)
        waiting = inv.read(self.a, record['id'])
        self.assertEqual(waiting['state'], 'queued')
        self.assertGreaterEqual(waiting['retry_at'], deadline)
        self.assertEqual(len(self.manager.all_jobs()), 2)

    def test_exhausted_legacy_private_report_gets_one_upgrade_attempt(self):
        parent = self.seed(shared=False); survey.control(self.manager, self.a, 'start')
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        inv.maintain(self.manager)
        record = inv.read(self.a, record['id'])
        first = self.manager.read(self.a, record['job_id'])
        folder = self.manager.directory(self.a, first['id'])
        atomic_json(folder / 'job.json', {**first, 'state': 'complete'})
        atomic_json(folder / 'investigation.json', {'state': 'needs_followup', 'retryable': True, 'issue': 'CTOI unavailable'})
        record.update(state='needs_followup', attempts=3, pipeline_version=0,
                      history=[{'job_id': first['id'], 'at': first['created_at'], 'source_hash': record['source_hash']}])
        atomic_json(inv.path_for(self.a, record['id']), record)
        self.assertTrue(inv.maintain(self.manager))
        updated = inv.read(self.a, record['id'])
        self.assertNotEqual(updated['job_id'], first['id'])
        self.assertEqual(updated['pipeline_version'], INVESTIGATION_VERSION)
        self.assertEqual(updated['attempts'], 1)
        self.assertFalse(inv.maintain(self.manager))
        self.assertEqual(inv.listing(self.manager, self.b)['items'], [])

    def test_retry_carries_repaired_flux_forward_without_rerunning_it(self):
        from app.discovery.investigation_science import SOURCE_VERSION
        from app.discovery.reports import VETTING_VERSION
        result = copy.deepcopy(self.result)
        result.update(vetting_version=2, star={'ra': 12, 'teff': None})
        result['candidates'][0]['vetting'].update(status='not_evaluated', missing_stellar=['teff'])
        parent = self.seed(result=result); survey.control(self.manager, self.a, 'start')
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        inv.maintain(self.manager)
        first = self.manager.read(self.a, inv.read(self.a, record['id'])['job_id'])
        def vet(directory, data):
            data['vetting_version'] = VETTING_VERSION
        def source(directory, data, candidate, progress):
            return {'status': 'clear', 'finding': 'Passed', 'method_version': SOURCE_VERSION,
                    'input_sha256': source_identity(data, candidate)}
        with patch('app.discovery.investigation_science.refresh_catalogs'), patch('app.discovery.archive.star_details', return_value={'123': result['star']}), patch('app.discovery.reports.build_reports', side_effect=vet) as build, patch('app.discovery.investigation_science.source_check', side_effect=source) as pixels:
            run(self.manager.directory(self.a, first['id']), first, lambda *a: None)
            atomic_json(self.manager.directory(self.a, first['id']) / 'job.json', {**first, 'state': 'complete'})
            request = {k: first[k] for k in ('targets', 'sectors', 'source', 'period_min', 'period_max', 'trend_days', 'mask_known', 'source_job', 'source_hash', 'rank', 'parent_job')}
            second = self.manager.create(SHARED_OWNER, {**request, 'operation': 'investigate', 'shared': True, 'survey': True, 'reuse_job': first['id']})
            run(self.manager.directory(self.a, second['id']), second, lambda *a: None)
        numerical = [c for c in build.call_args_list if c.kwargs.get('vet', True)]
        self.assertEqual(len(numerical), 1, 'Figures may be drawn; measurements are not recomputed')
        self.assertEqual(pixels.call_count, 1)
        saved = json.loads((self.manager.directory(self.a, second['id']) / 'result-123.json').read_text())
        self.assertEqual(saved['vetting_version'], VETTING_VERSION)
        self.assertFalse(saved['investigation_flux_repair']['recomputed'])

    def test_previously_ready_evidence_is_reassessed_once_on_a_method_upgrade(self):
        parent = self.seed(); survey.control(self.manager, self.a, 'start')
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        inv.maintain(self.manager)
        record = inv.read(self.a, record['id'])
        first = self.manager.read(self.a, record['job_id'])
        folder = self.manager.directory(self.a, first['id'])
        atomic_json(folder / 'job.json', {**first, 'state': 'complete'})
        atomic_json(folder / 'investigation.json', {'state': 'ready', 'retryable': False, 'issue': 'Earlier policy passed'})
        record['pipeline_version'] = INVESTIGATION_VERSION - 1
        atomic_json(inv.path_for(self.a, record['id']), record)
        self.assertTrue(inv.maintain(self.manager))
        updated = inv.read(self.a, record['id'])
        self.assertNotEqual(updated['job_id'], first['id'])
        self.assertEqual(updated['pipeline_version'], INVESTIGATION_VERSION)
        self.assertEqual(len(updated['history']), 1)
        self.assertFalse(inv.maintain(self.manager))

    def test_new_source_releases_old_backoff_and_updates_period(self):
        import time
        parent = self.seed()
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        record.update(retry_at=time.time() + 86400, attempts=3)
        atomic_json(inv.path_for(self.a, record['id']), record)
        later = self.seed()
        later.update(parent_job=parent['id'], operation='followup')
        folder = self.manager.directory(self.a, later['id'])
        atomic_json(folder / 'job.json', later)
        result = copy.deepcopy(self.result); result['candidates'][0]['period_days'] = 3.01
        atomic_json(folder / 'result-123.json', result)
        changed = inv.create(self.manager, self.a, later['id'], '123', 1)
        self.assertEqual(changed['period_days'], 3.01)
        self.assertEqual(changed['retry_at'], 0)
        self.assertEqual(changed['attempts'], 0)

    def test_new_covariance_hypothesis_gets_full_flux_checks_with_unchanged_stellar_inputs(self):
        from app.discovery.reports import VETTING_VERSION, COVARIANCE_PHOTOMETRY_VERSION
        result = copy.deepcopy(self.result)
        result.update(vetting_version=VETTING_VERSION, star={'teff': 5800, 'radius': 1., 'mass': 1., 'logg': 4.4})
        candidate = result['candidates'][0]
        candidate['covariance_review'] = {'origin': 'covariance', 'alert': True}
        candidate['vetting'] = {'status': 'not_evaluated', 'reason': 'LEO flux checks have not been run'}
        def measure(_directory, _result, selected):
            selected['vetting'] = {'status': 'concern', 'metrics': {'MES': 10},
                                  'photometry_policy': {'version': COVARIANCE_PHOTOMETRY_VERSION}}
        with patch('app.discovery.archive.star_details') as stars, \
                patch('app.discovery.reports.vet_covariance_hypothesis', side_effect=measure) as build:
            repair_flux(Path(self.tmp.name), result, lambda *a: None, 1)
            repair_flux(Path(self.tmp.name), result, lambda *a: None, 1)
        build.assert_called_once()
        stars.assert_not_called()
        self.assertEqual(candidate['vetting']['status'], 'concern')
        self.assertTrue(candidate['covariance_review']['alert'])

    def test_stellar_repair_reuses_photometry_and_preserves_source_images(self):
        import os
        result = copy.deepcopy(self.result)
        result.update(vetting_version=2, star={'ra': 12, 'dec': 10})
        result['candidates'][0]['vetting'].update(status='not_evaluated', missing_stellar=['teff'])
        folder = Path(self.tmp.name) / 'repair'; folder.mkdir()
        original = Path(self.tmp.name) / 'original.png'; original.write_bytes(b'original plot')
        os.link(original, folder / 'figure-123-fold-1.png')
        def vet(directory, data):
            self.assertEqual(data['star']['ra'], 12)
            self.assertEqual(data['star']['teff'], 5800)
            (directory / 'figure-123-fold-1.png').write_bytes(b'updated plot')
            data['candidates'][0]['vetting'] = {'status': 'clear'}
            data['vetting_version'] = 3
        with patch('app.discovery.archive.star_details', return_value={'123': {'teff': 5800, 'ra': None}}), patch('app.discovery.reports.build_reports', side_effect=vet) as build:
            repair_flux(folder, result, lambda *a: None, 1)
            repair_flux(folder, result, lambda *a: None, 1)
        self.assertEqual(build.call_count, 1)
        self.assertEqual(original.read_bytes(), b'original plot')
        self.assertTrue(result['investigation_flux_repair']['recomputed'])
        self.assertFalse(result['investigation_flux_repair']['retryable'])

    def test_deferred_search_figures_are_drawn_for_the_investigated_signal_only(self):
        import os
        from app.discovery.investigation_science import draw_transit
        folder = Path(self.tmp.name) / 'draw'; folder.mkdir()
        original = Path(self.tmp.name) / 'search-lightcurve.png'; original.write_bytes(b'search plot')
        os.link(original, folder / 'figure-123-lightcurve.png')
        result = copy.deepcopy(self.result)
        candidate = result['candidates'][0]
        candidate['figures'] = []
        def render(directory, data, **options):
            (directory / 'figure-123-lightcurve.png').write_bytes(b'investigation plot')
            data['candidates'][0]['figures'] = [{'file': 'figure-123-fold-1.png'}]
        with patch('app.discovery.reports.build_reports', side_effect=render) as build:
            draw_transit(folder, result, candidate, lambda *a: None)
            draw_transit(folder, result, candidate, lambda *a: None)
        build.assert_called_once()
        self.assertEqual(build.call_args.kwargs, {'vet': False, 'ranks': {1}}, 'Saved measurements only, this signal only')
        self.assertEqual(original.read_bytes(), b'search plot', 'The search evidence is not overwritten through a link')
        self.assertEqual(candidate['figures'][0]['file'], 'figure-123-fold-1.png')
        with patch('app.discovery.reports.build_reports') as build:
            draw_transit(folder, {**result, 'candidate_input_issue': 'No measurements'}, {**candidate, 'figures': []}, lambda *a: None)
        build.assert_not_called()

    def test_genuinely_missing_stellar_data_is_not_invented_or_recomputed_repeatedly(self):
        from app.discovery.reports import VETTING_VERSION
        result = copy.deepcopy(self.result)
        result.update(vetting_version=VETTING_VERSION, star={'ra': 12, 'dec': 10, 'teff': None})
        result['candidates'][0]['vetting'].update(status='not_evaluated', missing_stellar=['teff', 'mass'])
        with patch('app.discovery.archive.star_details', return_value={'123': result['star']}), patch('app.discovery.reports.build_reports') as build:
            repair_flux(Path(self.tmp.name), result, lambda *a: None, 1)
        build.assert_not_called()
        self.assertIsNone(result['star']['teff'])
        self.assertFalse(result['investigation_flux_repair']['retryable'])
        report = summarize(result, result['candidates'][0], {'status': 'clear', 'finding': 'Passed'}, {'status': 'not_evaluated'})
        self.assertEqual(report['state'], 'needs_followup')
        self.assertEqual(next(c for c in report['checks'] if c['key'] == 'flux')['finding'], 'Stellar properties missing')

    def test_private_investigation_survives_restart(self):
        parent = self.seed(shared=False)
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        survey.control(self.manager, self.a, 'start'); inv.maintain(self.manager)
        job_id = inv.read(self.a, record['id'])['job_id']
        with patch('app.discovery.manager.Thread.start'):
            self.manager.start()
        self.assertEqual(self.manager.read(self.a, job_id)['state'], 'queued')

    def test_investigation_queues_alongside_searches_without_walking_history(self):
        parent = self.seed()
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        self.manager.create(SHARED_OWNER, {'targets': ['456'], 'shared': True})
        survey.control(self.manager, self.a, 'start')
        with patch.object(self.manager, 'all_jobs', side_effect=AssertionError('History must use the index')):
            self.assertTrue(inv.maintain(self.manager))
            self.assertFalse(inv.maintain(self.manager))
        active = inv.read(self.a, record['id'])
        self.assertEqual(active['attempts'], 1)
        self.assertEqual(self.manager.read(self.a, active['job_id'])['operation'], 'investigate')

    def test_manual_priority_then_automatic_progress_with_a_permanent_survey_backlog(self):
        import os
        automatic = inv.create(self.manager, self.a, self.seed()['id'], '123', 1)
        stored = inv.read(self.a, automatic['id']); stored['automatic'] = True
        atomic_json(inv.path_for(self.a, automatic['id']), stored)
        os.utime(inv.path_for(self.a, automatic['id']), (1, 1))  # Older, so first by age alone.
        requested = inv.create(self.manager, self.a, self.seed(shared=False)['id'], '123', 1)
        for target in range(max(12, self.manager.worker_count * 4)):
            self.manager.create(SHARED_OWNER, {'targets': [str(1000 + target)], 'shared': True, 'survey': True})
        survey.control(self.manager, self.a, 'start')
        self.assertTrue(inv.maintain(self.manager))
        self.assertEqual(inv.read(self.a, requested['id'])['attempts'], 1)
        self.assertEqual(inv.read(self.a, automatic['id'])['attempts'], 0, 'Requested investigations start first')
        self.assertTrue(inv.maintain(self.manager), 'The second existing worker can investigate too')
        self.assertFalse(inv.maintain(self.manager), 'Admission stays bounded and cannot duplicate either attempt')
        job = self.manager.read(self.a, inv.read(self.a, requested['id'])['job_id'])
        atomic_json(self.manager.directory(self.a, job['id']) / 'job.json', {**job, 'state': 'complete'})
        atomic_json(self.manager.directory(self.a, job['id']) / 'investigation.json', {'state': 'ready', 'retryable': False, 'issue': 'Saved'})
        self.assertFalse(inv.maintain(self.manager), 'The automatic investigation is already admitted')
        self.assertEqual(inv.read(self.a, automatic['id'])['attempts'], 1, 'The backlog cannot starve the reserved investigation turn')

    def test_index_cursor_revisits_updated_terminal_jobs_and_ignores_render_copies(self):
        result = copy.deepcopy(self.result)
        result['candidates'][0]['vetting']['status'] = 'concern'
        parent = self.seed(result=result)
        inv.maintain(self.manager)
        self.assertEqual(inv.visible(self.a), [])
        directory = self.manager.directory(self.a, parent['id'])
        atomic_json(directory / 'result-123.json', self.result)
        atomic_json(directory / 'job.json', parent)
        inv.maintain(self.manager)
        self.assertEqual(len(inv.visible(self.a)), 1)
        child = self.manager.create(SHARED_OWNER, {'operation': 'render', 'targets': ['123'],
            'parent_job': parent['id'], 'shared': True})
        child_directory = self.manager.directory(self.a, child['id'])
        atomic_json(child_directory / 'result-123.json', self.result)
        atomic_json(child_directory / 'job.json', {**child, 'state': 'complete'})
        with patch('app.discovery.investigations.create', side_effect=AssertionError('Already inspected')):
            inv.maintain(self.manager)

    def test_wait_state_reads_all_pooled_workers_and_detail_does_not_mutate_cached_arrays(self):
        parent = self.seed()
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        other = self.manager.create(SHARED_OWNER, {'targets': ['456'], 'shared': True})
        atomic_json(self.manager.directory(self.a, other['id']) / 'job.json', {**other, 'state': 'running'})
        self.assertIsNone(self.manager.current)
        self.assertEqual(inv.public_record(self.manager, self.a, record)['wait_reason'], 'worker')
        cached = {'id': parent['id'], 'state': 'complete', 'results': [copy.deepcopy(self.result)]}
        cached['results'][0].update(curve=[1, 2], periodogram=[3, 4])
        cached['results'][0]['candidates'][0].update(folded=[5, 6], events=[7, 8])
        with patch.object(self.manager, 'status', return_value=cached):
            public = inv.public_record(self.manager, self.a, {**record, 'job_id': parent['id'], 'state': 'ready'}, detail=True)
        self.assertNotIn('curve', public['job']['results'][0])
        self.assertNotIn('events', public['job']['results'][0]['candidates'][0])
        self.assertEqual(cached['results'][0]['curve'], [1, 2])
        self.assertEqual(cached['results'][0]['candidates'][0]['events'], [7, 8])

    def test_npz_lanes_source_references_and_automatic_pixel_evidence_survive_investigation_export(self):
        from app.discovery.cadence import read_table, write_table
        from app.discovery.evidence import snapshot_source
        parent = self.seed()
        source = self.manager.directory(self.a, parent['id'])
        (source / 'curve-123.csv').unlink()
        columns, rows = ['time_btjd', 'flux'], [[1400.125, 1.001], [1400.25, .999]]
        for stem in ('curve-123', 'curve-123-baseline', 'curve-123-enhanced', 'heldout-123-2'):
            write_table(source / (stem + '.npz'), columns, rows)
        for role in ('source', 'attribution-source', 'render-source'):
            snapshot_source(source, {}, role)
        (source / 'pixels-123-1.fits').write_bytes(b'retained-public-pixel-fixture')
        atomic_json(source / 'source-123-1.json', {'status': 'clear'})
        original = (source / 'result-123.json').read_bytes()
        record = inv.create(self.manager, self.a, parent['id'], '123', 1)
        survey.control(self.manager, self.a, 'start'); inv.maintain(self.manager)
        job_id = inv.read(self.a, record['id'])['job_id']
        job = self.manager.read(self.a, job_id)
        destination = self.manager.directory(self.a, job_id)
        with patch('app.discovery.investigation_science.refresh_catalogs') as refresh, patch(
                'app.discovery.investigation_science.source_check', return_value={'status': 'clear', 'finding': 'Passed'}):
            run(destination, job, lambda *args: None)
        self.assertEqual(refresh.call_args.args[1], destination)
        self.assertEqual(read_table(destination / 'curve-123-baseline.npz')['time_btjd'].tolist(), [1400.125, 1400.25])
        self.assertEqual((destination / 'original-result.json').read_bytes(), original)
        atomic_json(destination / 'job.json', {**job, 'state': 'complete'})
        response = self.client.get(f'/discovery/{self.a}/jobs/{job_id}/export')
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            for name in ('curve-123.npz', 'curve-123-baseline.npz', 'curve-123-enhanced.npz',
                         'curve-123-baseline.meta.json', 'heldout-123-2.npz', 'TIC-123.csv',
                         'source/app/discovery/science.py', 'attribution-source/app/discovery/pixels.py',
                         'render-source/app/discovery/reports.py', 'pixels-123-1.fits',
                         'replot_investigation_source.py', 'replot_source.py'):
                self.assertIn(name, archive.namelist())
            self.assertEqual(archive.read('original-result.json'), original)

    def test_catalog_outage_retains_prior_tce_and_passes_cadence_context(self):
        result = copy.deepcopy(self.result)
        result['known']['signals'] = [{'source': 'TCE', 'name': 'TCE 123.1', 'period': 3.}]
        current = {'signals': [], 'checks': [{'source': 'TCE (selected sectors)', 'status': 'unavailable'}]}
        directory = Path(self.tmp.name)
        with patch('app.discovery.archive.known_signals', return_value=current), patch('app.discovery.recheck.refresh_matches') as matches:
            refresh_catalogs(result, directory)
        self.assertEqual(result['known']['signals'][0]['name'], 'TCE 123.1')
        self.assertTrue(result['known']['signals'][0]['retained_from_previous_check'])
        matches.assert_called_once_with(result, directory)

    def test_timing_selection_uses_only_current_definitive_revisions_near_observations(self):
        from datetime import date
        from app.discovery.tess_timing import select_kernels
        names = ['TESS_EPH_DEF_2026005_20.bsp', 'TESS_EPH_DEF_2026005_21.bsp',
                 'TESS_EPH_PRE_2026005_21.bsp', 'TESS_EPH_DEF_2025050_21.bsp',
                 '../TESS_EPH_DEF_2026005_21.bsp', 'TESS_EPH_DEF_2026010_21.bsp']
        self.assertEqual(select_kernels(names, date(2026, 1, 1), date(2026, 1, 5)),
                         ['TESS_EPH_DEF_2026005_21.bsp', 'TESS_EPH_DEF_2026010_21.bsp'])

    def test_current_timing_requires_complete_coverage_and_preserves_provenance(self):
        from app.discovery.tess_timing import load_current_kernels
        from astropy.time import Time
        name = 'TESS_EPH_DEF_2026005_21.bsp'
        times = [Time('2026-01-01', scale='tdb').jd, Time('2026-01-02', scale='tdb').jd]
        retained = Path(self.tmp.name) / 'pixels'; retained.mkdir()
        downloads = []
        with patch('app.discovery.tess_timing.cached_json', return_value=[name]), patch('app.discovery.tess_timing.request_bytes', return_value=b'kernel'), patch('spiceypy.str2et', return_value=[10., 20.]), patch('spiceypy.spkcov', return_value=[0., 30.]), patch('spiceypy.furnsh') as furnish:
            load_current_kernels(retained, times, downloads)
            furnish.assert_called_once()
        self.assertEqual(downloads[0]['type'], 'TESS definitive orbit ephemeris')
        self.assertEqual(downloads[0]['coverage_et'], [0., 30.])
        self.assertEqual(len(downloads[0]['sha256']), 64)
        with patch('app.discovery.tess_timing.cached_json', return_value=[name]), patch('spiceypy.str2et', return_value=[10., 20.]), patch('spiceypy.spkcov', return_value=[0., 15.]), patch('spiceypy.furnsh'):
            with self.assertRaisesRegex(ArchiveError, 'coverage is incomplete'):
                load_current_kernels(retained, times, downloads)

    def test_timing_kernels_download_once_and_link_into_each_report(self):
        from app.discovery.tess_timing import shared_kernel
        name = 'TESS_EPH_DEF_2026005_21.bsp'
        first, second = (Path(self.tmp.name) / folder for folder in ('first', 'second'))
        first.mkdir(); second.mkdir()
        with patch('app.discovery.tess_timing.request_bytes', return_value=b'kernel') as download:
            path, fresh = shared_kernel(name, first)
            again, cached = shared_kernel(name, second)
        download.assert_called_once()
        self.assertEqual((fresh, cached), (6, 0), 'Only the first report pays for the download')
        self.assertEqual((path.read_bytes(), again.read_bytes()), (b'kernel', b'kernel'))
        self.assertEqual(path.stat().st_ino, again.stat().st_ino, 'Hard-linked, so the evidence costs no extra disk')

    def test_subprocess_allows_retained_cutout_but_keeps_per_file_guard(self):
        import subprocess
        import sys
        code = '''
import errno, json, pathlib, resource, runpy, signal, sys, tempfile
from types import SimpleNamespace
from unittest.mock import patch, MagicMock
from app.discovery import archive
set_limit = resource.setrlimit
def file_limit(kind, limits):
    if kind == resource.RLIMIT_FSIZE:
        set_limit(kind, limits)
def investigate(directory, request, progress):
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    with (directory / 'cutout.fits.gz').open('wb', buffering=0) as stream:
        stream.seek(48 * 1024**2 - 1)
        stream.write(b'x'); stream.flush()
        try:
            stream.seek(64 * 1024**2)
            stream.write(b'x'); stream.flush()
        except OSError as exc:
            assert exc.errno == errno.EFBIG
        else:
            raise AssertionError('Oversized file was allowed')
with tempfile.TemporaryDirectory() as tmp:
    pathlib.Path(tmp, 'job.json').write_text(json.dumps({'operation':'investigate'}))
    sys.argv = ['app.discovery.process', tmp]
    with patch.dict(sys.modules, {
        'app.discovery.science': SimpleNamespace(load_curve=None, search=None),
        'app.discovery.investigation_science': SimpleNamespace(run=investigate)
    }), patch.object(sys, 'platform', 'linux'), patch.object(resource, 'setrlimit', side_effect=file_limit):
        runpy.run_module('app.discovery.process', run_name='__main__')
'''
        with patch.dict('os.environ', {'EXORELAY_DISCOVERY_FILE_BYTES': str(64 * 1024**2)}):
            result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)



class ViewerTests(unittest.TestCase):
    def test_detail_keeps_only_what_the_page_draws_for_this_signal(self):
        result = {'tic': '123', 'source_checks': {'signals': ['large'] * 1000}, 'curve': [[0, 1]] * 1000,
                  'candidates': [{'rank': 1, 'figures': [{'file': 'fold-1.png'}], 'folded': [[0, 1]] * 500},
                                 {'rank': 2, 'figures': [{'file': 'fold-2.png'}]}],
                  'followup': {'joint': {'signals': [{'rank': 2, 'figure': {'file': 'joint-2.png'}, 'samples': [1] * 500}]}}}
        self.assertEqual(inv.viewer_result(result, 2), {'tic': '123', 'candidates': [{'rank': 2, 'figures': [{'file': 'fold-2.png'}]}],
                                                       'followup': {'joint': {'signals': [{'rank': 2, 'figure': {'file': 'joint-2.png'}}]}}})
        self.assertEqual(inv.viewer_result(result, 1), {'tic': '123', 'candidates': [{'rank': 1, 'figures': [{'file': 'fold-1.png'}]}]})


class CutoutTests(unittest.TestCase):
    def cutout(self, folder, legacy):
        """A TESScut-shaped file built from a retained sector-107 cutout's recorded values."""
        from astropy.io import fits
        import numpy as np
        primary = fits.PrimaryHDU()
        primary.header.update(SECTOR=107, CAMERA=4, CCD=4)
        flux = fits.Column(name='FLUX', format='441E', dim='(21,21)', array=np.ones((2, 21, 21), dtype=np.float32))
        table = fits.BinTableHDU.from_columns([fits.Column(name='TIME', format='D', array=[3500., 3500.1]), flux], name='PIXELS')
        aperture = fits.ImageHDU(np.ones((21, 21), dtype=np.int32), name='APERTURE')
        aperture.header.update(CRPIX1=10.993508632053, CRPIX2=11.00320167856, CRVAL1=89.46221945549, CRVAL2=-11.41966969772)
        if legacy:
            table.header.update({'1CRV4P': 1831, '2CRV4P': 751})
        path = Path(folder) / ('legacy.fits.gz' if legacy else 'sector-107.fits.gz')
        fits.HDUList([primary, table, aperture]).writeto(path)
        return path

    def test_astrocut_1_cutouts_get_the_recorded_legacy_wcs_and_corner(self):
        from astropy.io import fits
        from app.discovery.investigation_science import legacy_cutout
        with tempfile.TemporaryDirectory() as folder:
            path = self.cutout(folder, legacy=False)
            original = path.read_bytes()
            with legacy_cutout(str(path)) as readable:
                self.assertNotEqual(readable, str(path))
                with fits.open(readable) as hdus:
                    header = hdus[1].header
                    self.assertEqual((header['1CRV4P'], header['2CRV4P']), (1831, 751), 'The corner TESScut recorded for this cutout')
                    self.assertAlmostEqual(header['1CRPX4'], 10.993508632053)
                    self.assertAlmostEqual(header['2CRVL4'], -11.41966969772)
            self.assertFalse(Path(readable).exists(), 'The working copy is temporary')
            self.assertEqual(path.read_bytes(), original, 'The retained download is unchanged')
            legacy = self.cutout(folder, legacy=True)
            with legacy_cutout(str(legacy)) as readable:
                self.assertEqual(readable, str(legacy), 'Files TESScut already describes are read as they are')

if __name__ == '__main__':
    unittest.main()
