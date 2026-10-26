import json
from pathlib import Path
import tempfile
import time
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import numpy as np

from app.discovery import archive, recheck, survey
from app.discovery.manager import DiscoveryManager, SHARED_OWNER
from app.discovery.reports import photometry_only_metrics


class CatalogRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict('os.environ', {'EXORELAY_WORK_ROOT': self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_nasa_fallback_does_not_claim_ctoi_coverage_and_outage_is_shared(self):
        def fetch(url, **kwargs):
            if 'exofop.' in url:
                raise archive.ArchiveError('Connection refused')
            return json.dumps([{'tid': 123, 'toi': '42.01', 'pl_orbper': 3., 'pl_tranmid': 2457000., 'tfopwg_disp': 'PC'}]).encode()
        with patch.object(archive, 'request_bytes', side_effect=fetch) as request, self.assertLogs(level='WARNING'):
            signals, checks = archive.exofop_catalogs()
            repeated = archive.exofop_catalogs()
        self.assertEqual(request.call_count, 3)
        self.assertEqual((signals, checks), repeated)
        self.assertEqual(signals[0]['source'], 'TOI')
        self.assertEqual(signals[0]['tic'], '123')
        self.assertEqual(checks[0]['status'], 'checked')
        self.assertEqual(checks[0]['provider'], 'NASA Exoplanet Archive')
        self.assertEqual(checks[1]['status'], 'unavailable')
        self.assertGreater(checks[1]['retry_at'], time.time())

    def test_stale_positive_snapshot_survives_outage_without_claiming_absence(self):
        with patch.object(archive.time, 'time', return_value=100000):
            first = archive.catalog_snapshot('fixture', lambda: {'rows': [{'tic': '123'}]})
        with patch.object(archive.time, 'time', return_value=130000), self.assertLogs(level='WARNING'):
            def unavailable():
                raise archive.ArchiveError('offline')
            later = archive.catalog_snapshot('fixture', unavailable)
        self.assertEqual(later['rows'], first['rows'])
        self.assertEqual(later['checked_at'], first['checked_at'])
        self.assertEqual(later['status'], 'stale')

    def test_schema_errors_and_html_are_not_empty_catalog_successes(self):
        for content in (b'<html>Unavailable</html>', b'TIC ID,Period (days)\n123,3\n', b'TIC ID,TOI,Period (days)\n'):
            with self.assertRaises(archive.ArchiveError):
                archive.parse_exofop(content, 'TOI')
        parsed = archive.parse_exofop(b'\xef\xbb\xbfTIC ID, CTOI ,Period (days),Epoch (BJD),User Disposition\n123,123.01,3,2457000,PC\n', 'CTOI')
        self.assertEqual(parsed[0]['name'], 'CTOI 123.01')
        self.assertEqual(parsed[0]['epoch'], 2457000)

    def test_maintenance_response_is_bounded_specific_and_not_immediately_retried(self):
        response = SimpleNamespace(status_code=503, headers={'Retry-After': '7200'},
                                   iter_content=lambda size: iter([b'<title>ExoFOP - temporary maintenance</title>']))
        client = SimpleNamespace(request=lambda *args, **kwargs: nullcontext(response))
        with patch('app.discovery.network.session', return_value=client), patch.object(archive.time, 'time', return_value=100000):
            with self.assertRaises(archive.ArchiveError) as caught:
                archive.request_bytes('https://exofop.ipac.caltech.edu/tess/download_ctoi.php')
        self.assertEqual(str(caught.exception), 'ExoFOP is under maintenance.')
        self.assertEqual(caught.exception.failure_kind, 'service')
        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(caught.exception.retry_at, 107200)

    def test_manual_retry_refreshes_failed_cache_once_per_minute_and_recovers(self):
        failure = archive.ArchiveError('ExoFOP is under maintenance.', failure_kind='service', status_code=503)
        with patch.object(archive.time, 'time', return_value=100000), self.assertLogs(level='WARNING'):
            first = archive.catalog_snapshot('outage', lambda: (_ for _ in ()).throw(failure))
        self.assertEqual(first['http_status'], 503)
        with patch.object(archive.time, 'time', return_value=100030), archive.retry_failed_catalogs():
            shared = archive.catalog_snapshot('outage', lambda: self.fail('Must respect one-minute service cooldown'))
        self.assertEqual(shared, first)
        with patch.object(archive.time, 'time', return_value=100061), archive.retry_failed_catalogs():
            recovered = archive.catalog_snapshot('outage', lambda: {'rows': [{'tic': '123'}]})
            repeated = archive.catalog_snapshot('outage', lambda: self.fail('Do not refetch successful snapshots'))
        self.assertEqual(recovered['status'], 'checked')
        self.assertNotIn('retry_at', recovered)
        self.assertEqual(repeated, recovered)

    def test_failure_backoff_grows_and_preserves_original_positive_snapshot(self):
        now = 100000
        with patch.object(archive.time, 'time', return_value=now):
            original = archive.catalog_snapshot('shared-outage', lambda: {'rows': [{'tic': '123'}]})
        now += 30000
        for delay in (3600, 7200, 14400, 21600, 21600):
            with patch.object(archive.time, 'time', return_value=now), self.assertLogs(level='WARNING'):
                def unavailable():
                    raise archive.ArchiveError('Maintenance', failure_kind='service')
                snapshot = archive.catalog_snapshot('shared-outage', unavailable)
            self.assertEqual(snapshot['retry_at'], now + delay)
            self.assertEqual(snapshot['rows'], original['rows'])
            self.assertEqual(snapshot['snapshot_sha256'], original['snapshot_sha256'])
            self.assertEqual(snapshot['status'], 'stale')
            now = snapshot['retry_at'] + 1

    def test_manual_retry_still_honors_provider_retry_after(self):
        def limited():
            raise archive.ArchiveError('Rate limited', failure_kind='service', status_code=429, retry_at=107200)
        with patch.object(archive.time, 'time', return_value=100000), self.assertLogs(level='WARNING'):
            first = archive.catalog_snapshot('rate-limit', limited)
        with patch.object(archive.time, 'time', return_value=100061), archive.retry_failed_catalogs():
            waiting = archive.catalog_snapshot('rate-limit', lambda: self.fail('Must honor provider Retry-After'))
        self.assertEqual(first, waiting)
        with patch.object(archive.time, 'time', return_value=107201), archive.retry_failed_catalogs():
            recovered = archive.catalog_snapshot('rate-limit', lambda: {'rows': [{'tic': '123'}]})
        self.assertEqual(recovered['status'], 'checked')


class RecheckLifecycleTests(CatalogRecoveryTests):
    def test_unavailable_reference_review_retries_after_backoff_without_claiming_completion(self):
        from app.discovery.covariance.policy import VERSION, needs_repair
        manager, owner, parent, folder, entry_path = self.fixture()
        result = json.loads((folder / 'result-123.json').read_text())
        result.update(products=[{'sector': 1, 'pipeline': 'SPOC'}, {'sector': 2, 'pipeline': 'SPOC'}],
                      reference_covered_sectors=[1], analysis_lanes={'baseline': {'covered_sectors': [1]}},
                      covariance_review={'state': 'out_of_domain'})
        archive.atomic_json(folder / 'result-123.json', result)
        entry = json.loads(entry_path.read_text()); archive.atomic_json(entry_path, entry)
        state = survey.read(SHARED_OWNER)
        self.assertTrue(recheck.schedule(manager, state))
        child = manager.read(owner, state['active_job']); destination = manager.directory(owner, child['id'])
        result['covariance_review'] = {'version': VERSION, 'state': 'unavailable', 'reason': 'Numerical process interrupted'}
        archive.atomic_json(destination / 'result-123.json', result)
        (destination / 'curve-123.csv').write_text('retained reference photons')
        child.update(state='complete'); archive.atomic_json(destination / 'job.json', child)
        recheck.reconcile(manager, state)
        entry = json.loads(entry_path.read_text())
        self.assertNotIn('covariance_policy_attempted', entry)
        self.assertEqual(entry['covariance_policy_attempts'], 1)
        self.assertTrue(needs_repair(result))
        self.assertFalse(recheck.schedule(manager, {**state, 'next_recheck': 0}))
        with patch.object(recheck.time, 'time', return_value=entry['covariance_retry_at'] + 1):
            self.assertTrue(recheck.schedule(manager, {**state, 'next_recheck': 0}))

    def test_omitted_reference_review_repairs_saved_photons_without_catalog_requests(self):
        from app.discovery.covariance.policy import VERSION as COVARIANCE_VERSION
        manager, owner, parent, folder, entry_path = self.fixture()
        result_path = folder / 'result-123.json'
        result = json.loads(result_path.read_text())
        result.update(products=[{'sector': 1, 'pipeline': 'SPOC'}, {'sector': 2, 'pipeline': 'SPOC'}],
                      reference_covered_sectors=[1], analysis_lanes={'baseline': {'covered_sectors': [1]}},
                      covariance_review={'state': 'out_of_domain'})
        archive.atomic_json(result_path, result)
        original = result_path.read_bytes()
        (folder / 'curve-123-baseline.csv').write_text('retained reference photons')
        entry = json.loads(entry_path.read_text())
        entry['recheck_after'] = time.time() + 7 * 86400
        archive.atomic_json(entry_path, entry)
        state = survey.read(SHARED_OWNER)
        self.assertTrue(recheck.schedule(manager, state))
        child = manager.read(owner, state['active_job'])
        self.assertTrue(child['covariance_only'])
        self.assertNotIn('monitoring_policy_version', child)
        def apply_saved(directory, value, request):
            self.assertEqual((directory / 'curve-123-baseline.csv').read_text(), 'retained reference photons')
            value['covariance_review'] = {'state': 'complete', 'version': COVARIANCE_VERSION}
            value['candidates'].append({'rank': 2, 'period_days': 4., 'depth_ppm': 1000., 'transits': 3,
                                        'matches': [], 'covariance_review': {'origin': 'covariance', 'alert': True},
                                        'vetting': {'status': 'not_evaluated'}})
        destination = manager.directory(owner, child['id'])
        with patch('app.discovery.covariance.pipeline.apply_saved', side_effect=apply_saved), \
                patch.object(recheck, 'known_signals') as catalogs, patch.object(recheck, 'star_details') as stars:
            recheck.run(destination, child, lambda *a: None)
        catalogs.assert_not_called()
        stars.assert_not_called()
        saved = json.loads((destination / 'result-123.json').read_text())
        self.assertEqual(saved['known'], result['known'])
        self.assertTrue(saved['recheck']['covariance_updated'])
        self.assertEqual(saved['recheck']['new_covariance_alert_ranks'], [2])
        self.assertEqual(saved['followup']['status'], 'pending')
        self.assertEqual(result_path.read_bytes(), original)
        child.update(json.loads((destination / 'outcome.json').read_text()))
        archive.atomic_json(destination / 'job.json', child)
        recheck.reconcile(manager, state)
        entry = json.loads(entry_path.read_text())
        self.assertEqual(entry['covariance_policy_attempted'], COVARIANCE_VERSION)
        self.assertEqual(entry['watch_checked_at'], 0)
        self.assertFalse(recheck.schedule(manager, {**state, 'next_recheck': 0}))

    def fixture(self):
        manager = DiscoveryManager()
        owner = uuid4()
        survey.control(manager, owner, 'start')
        parent = manager.create(SHARED_OWNER, {'targets': ['123'], 'sectors': [1], 'source': 'auto',
            'period_min': .5, 'period_max': 15., 'trend_days': 2., 'mask_known': False, 'survey': True, 'shared': True})
        folder = manager.directory(owner, parent['id'])
        original = {'tic': '123', 'star': {}, 'vetting_version': 2,
            'known': {'signals': [], 'checks': [{'source': 'TOI', 'status': 'unavailable'}]},
            'candidates': [{'rank': 1, 'period_days': 3., 'depth_ppm': 5000., 'transits': 4, 'matches': [], 'vetting': {'status': 'clear'}}]}
        archive.atomic_json(folder / 'result-123.json', original)
        (folder / 'curve-123.csv').write_text('retained photometry')
        parent.update(state='complete', message='Complete')
        archive.atomic_json(folder / 'job.json', parent)
        key = survey.entry_key('123', 1)
        entry_path = survey.directory(SHARED_OWNER) / 'entries' / f'{key}.json'
        archive.atomic_json(entry_path, {'tic': '123', 'sector': 1, 'job_id': parent['id'], 'state': 'complete',
            'completed_at': time.time(), 'signals': survey.summarize({'results': [original]}), 'errors': {}})
        return manager, owner, parent, folder, entry_path

    def two_transit_fixture(self):
        manager, owner, parent, folder, entry_path = self.fixture()
        result_file = folder / 'result-123.json'
        result = json.loads(result_file.read_text())
        result.update(created_at=time.time(), known={'lookup_version': 2, 'signals': [], 'checks': [{'source': 'TOI', 'status': 'checked'}]})
        result['candidates'][0].update(transits=2, vetting={
            'status': 'concern', 'metrics': {'N_transit': 2, 'new_N_transit': 2, 'new_MES': 20},
            'thresholds': {'N_transit': 3, 'MES': 6.2},
            'checks': [{'test': 'invalid_transits', 'status': 'concern', 'description': 'not enough valid transits', 'missing_metrics': []}]})
        archive.atomic_json(result_file, result)
        entry = json.loads(entry_path.read_text())
        entry.update(signals=survey.summarize({'results': [result]}), recheck_after=time.time() + 7 * 86400)
        archive.atomic_json(entry_path, entry)
        return manager, owner, parent, folder, entry_path

    def test_saved_two_transit_rejection_is_reclassified_without_rerunning_photometry(self):
        manager, owner, parent, folder, entry_path = self.two_transit_fixture()
        original = (folder / 'result-123.json').read_bytes()
        state = survey.read(SHARED_OWNER)
        self.assertTrue(recheck.schedule(manager, state))
        child = manager.read(owner, state['active_job'])
        dest = manager.directory(owner, child['id'])
        with patch.object(recheck, 'known_signals', return_value={'signals': [], 'checks': [{'source': 'TOI', 'status': 'checked'}]}), patch.object(recheck, 'star_details', return_value={}), patch('app.discovery.reports.build_reports') as reports:
            recheck.run(dest, child, lambda *args: None)
        reports.assert_not_called()
        child.update(json.loads((dest / 'outcome.json').read_text()))
        archive.atomic_json(dest / 'job.json', child)
        recheck.reconcile(manager, state)
        entry = json.loads(entry_path.read_text())
        self.assertEqual(survey.signal_group(entry['signals'][0]), 'incomplete')
        self.assertTrue(entry['signals'][0]['followup_eligible'])
        self.assertEqual(entry['watch_checked_at'], 0)
        self.assertEqual((folder / 'result-123.json').read_bytes(), original)
        self.assertFalse(recheck.schedule(manager, {**state, 'next_recheck': 0}))

    def test_failed_policy_update_keeps_retry_backoff(self):
        manager, owner, parent, folder, entry_path = self.two_transit_fixture()
        state = survey.read(SHARED_OWNER)
        self.assertTrue(recheck.schedule(manager, state))
        child = manager.read(owner, state['active_job'])
        child['state'] = 'failed'
        archive.atomic_json(manager.directory(owner, child['id']) / 'job.json', child)
        recheck.reconcile(manager, state)
        self.assertFalse(recheck.schedule(manager, {**state, 'next_recheck': 0}))

    def test_policy_audit_survives_flux_recomputation(self):
        from app.discovery.vetting_policy import apply
        manager, owner, parent, folder, entry_path = self.two_transit_fixture()
        result_file = folder / 'result-123.json'
        result = json.loads(result_file.read_text())
        result['vetting_version'] = 0
        result['candidates'][0]['vetting']['status'] = 'not_evaluated'
        archive.atomic_json(result_file, result)
        state = survey.read(SHARED_OWNER)
        self.assertTrue(recheck.schedule(manager, state))
        child = manager.read(owner, state['active_job'])
        dest = manager.directory(owner, child['id'])
        def reports(directory, updated, **kwargs):
            apply(updated['candidates'][0]['vetting'])
        with patch.object(recheck, 'known_signals', return_value=result['known']), patch.object(recheck, 'star_details', return_value={}), patch('app.discovery.reports.build_reports', side_effect=reports):
            recheck.run(dest, child, lambda *args: None)
        updated = json.loads((dest / 'result-123.json').read_text())
        self.assertTrue(updated['recheck']['flux_recomputed'])
        self.assertEqual(updated['recheck']['policy_updated_ranks'], [1])

    def test_repair_updates_group_and_keeps_original_and_private_notes(self):
        manager, owner, parent, folder, entry_path = self.fixture()
        snapshot = (folder / 'result-123.json').read_bytes()
        manager.save(owner, parent['id'], '123', 1, 'unreviewed', 'Private note')
        state = survey.read(SHARED_OWNER)
        self.assertTrue(recheck.schedule(manager, state))
        child = manager.read(SHARED_OWNER, state['active_job'])
        dest = manager.directory(owner, child['id'])
        known = {'signals': [{'source': 'TOI', 'name': 'TOI 42.01', 'period': 3., 'disposition': 'PC'}],
                 'checks': [{'source': 'TOI', 'status': 'checked'}]}
        with patch.object(recheck, 'known_signals', return_value=known), patch.object(recheck, 'star_details', return_value={}), patch('app.discovery.reports.build_reports') as reports:
            recheck.run(dest, child, lambda *args: None)
        reports.assert_not_called()
        child.update(json.loads((dest / 'outcome.json').read_text()))
        archive.atomic_json(dest / 'job.json', child)
        recheck.reconcile(manager, state)
        entry = json.loads(entry_path.read_text())
        self.assertEqual(entry['job_id'], parent['id'])
        self.assertEqual(entry['latest_recheck'], child['id'])
        self.assertEqual(entry['signals'][0]['catalog_class'], 'unresolved')
        self.assertEqual(entry['signals'][0]['catalog_status'], 'checked')
        self.assertEqual((folder / 'result-123.json').read_bytes(), snapshot)
        self.assertEqual((dest / 'curve-123.csv').stat().st_ino, (folder / 'curve-123.csv').stat().st_ino)
        self.assertEqual(manager.status(owner, child['id'])['saved']['123:1']['notes'], 'Private note')
        self.assertEqual(manager.status(uuid4(), child['id'])['saved'], {})
        self.assertIsNone(state['active_job'])
        self.assertFalse(recheck.schedule(manager, {**state, 'next_recheck': 0}))
        # Restart after history commit but before the scheduler cursor commit.
        state['active_job'] = child['id']
        recheck.reconcile(manager, state)
        self.assertIsNone(state['active_job'])
        self.assertEqual(len(json.loads(entry_path.read_text())['rechecks']), 1)
        with patch.object(recheck, 'known_signals') as lookup:
            recheck.run(dest, child, lambda *args: None)
        lookup.assert_not_called()

    def test_failed_recheck_retries_later_without_replacing_original(self):
        manager, owner, parent, folder, entry_path = self.fixture()
        state = survey.read(SHARED_OWNER)
        recheck.schedule(manager, state)
        child = manager.read(owner, state['active_job'])
        child['state'] = 'failed'
        archive.atomic_json(manager.directory(owner, child['id']) / 'job.json', child)
        recheck.reconcile(manager, state)
        entry = json.loads(entry_path.read_text())
        self.assertNotIn('latest_recheck', entry)
        self.assertGreater(entry['recheck_after'], time.time() + 86000)
        self.assertIsNone(state['active_job'])

    def test_outage_does_not_remove_previous_positive_match(self):
        manager, owner, parent, folder, entry_path = self.fixture()
        original = json.loads((folder / 'result-123.json').read_text())
        original['known']['signals'] = [{'source': 'TOI', 'name': 'TOI 42.01', 'period': 3., 'disposition': 'PC'}]
        archive.atomic_json(folder / 'result-123.json', original)
        state = survey.read(SHARED_OWNER)
        recheck.schedule(manager, state)
        child = manager.read(owner, state['active_job'])
        dest = manager.directory(owner, child['id'])
        with patch.object(recheck, 'known_signals', return_value={'signals': [], 'checks': [{'source': 'TOI', 'status': 'unavailable'}]}), patch.object(recheck, 'star_details', return_value={}):
            recheck.run(dest, child, lambda *args: None)
        result = json.loads((dest / 'result-123.json').read_text())
        self.assertEqual(result['candidates'][0]['matches'][0]['name'], 'TOI 42.01')
        self.assertEqual(result['known']['checks'][0]['status'], 'unavailable')


class PartialVettingTests(unittest.TestCase):
    def lightcurve(self, single=False, odd_even=False):
        from leo_vetter.main import TCELightCurve
        t = np.arange(0, 20, .02)
        flux = 1 + np.random.default_rng(19).normal(0, .0005, len(t))
        epochs = np.round((t - .6) / 3.2)
        inside = abs((t - .6 + 1.6) % 3.2 - 1.6) < .06
        if single:
            inside &= epochs == 2
        flux[inside] -= np.where(epochs[inside] % 2 == 0, .01, .003) if odd_even else .006
        return TCELightCurve(123, t, flux, flux, np.full(len(t), .0005), 3.2, .6, .12)

    def test_single_event_and_odd_even_are_checked_without_stellar_metadata(self):
        checks, _ = photometry_only_metrics(self.lightcurve(single=True))
        self.assertEqual(next(c['status'] for c in checks if c['test'] == 'single_event'), 'concern')
        checks, _ = photometry_only_metrics(self.lightcurve(odd_even=True))
        self.assertEqual(next(c['status'] for c in checks if c['test'] == 'odd_even'), 'concern')
        self.assertEqual(next(c['status'] for c in checks if c['test'] == 'bad_fit'), 'not_evaluated')
        self.assertEqual(next(c['status'] for c in checks if c['test'] == 'large'), 'not_evaluated')

    def test_good_signal_is_not_falsely_promoted_or_rejected_for_missing_model(self):
        checks, _ = photometry_only_metrics(self.lightcurve())
        self.assertFalse(any(c['status'] == 'concern' for c in checks), checks)
        self.assertTrue(any(c['status'] == 'not_evaluated' for c in checks))
        self.assertEqual(next(c['status'] for c in checks if c['test'] == 'sinusoidal'), 'clear')


if __name__ == '__main__':
    unittest.main()
