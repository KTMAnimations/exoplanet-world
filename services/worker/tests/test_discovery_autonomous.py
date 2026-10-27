import copy
import json
import math
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from app.discovery import autonomous, decision, investigations, second_look, survey
from app.discovery.archive import atomic_json
from app.discovery.manager import SHARED_OWNER, DiscoveryManager
import test_second_look as fixture


def items(count=20):
    return [{'id': str(n), 'tic': str(n), 'run': 'r', 'tceid': str(n), 'category': n % 4,
             'tags': ['binary-host'] if n % 4 > 1 else [], 'period_days': 3., 'epoch_btjd': 1400.,
             'duration_hours': 2., 'depth_ppm': 1000., 'mes': 25. + n} for n in range(count)]


class SelectionTests(unittest.TestCase):
    def test_mast_transport_failure_keeps_its_outage_category(self):
        from app.discovery import archive
        failure = archive.ArchiveError('MAST unavailable', failure_kind='service', status_code=503, retry_at=1000.)
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {'EXOPLANET_WORLD_WORK_ROOT': folder}), \
                patch.object(archive, 'request_bytes', side_effect=failure):
            with self.assertRaises(archive.ArchiveError) as raised:
                archive.mast('fixture', {})
        self.assertIs(raised.exception, failure)

    def test_catalogued_binaries_are_never_selected(self):
        catalogued = [{**item, 'tags': ['eb-catalog'], 'category': 3} for item in items(3)]
        self.assertIsNone(autonomous.selection(catalogued, [], 100000.), 'Already categorized: nothing for an investigation to answer')
        self.assertTrue(second_look.triage({'tce_max_mult_ev': '20'}, eb_catalog=True)['hidden'])

    def test_budget_exploration_and_restart_deduplication(self):
        records = []
        chosen = []
        for n in range(4):
            item, selection = autonomous.selection(items(), records, 100000.)
            chosen.append(item['id'])
            self.assertEqual(selection['lane'], 'exploration' if n == 3 else 'priority')
            records.append({'created_at': 100000., 'state': 'needs_followup', 'selection': selection})
        self.assertEqual(len(set(chosen)), 4)
        self.assertIsNone(autonomous.selection(items(), json.loads(json.dumps(records)), 100001.))
        self.assertIsNotNone(autonomous.selection(items(), records, 200000.))
        for r in records:
            r['state'] = 'queued'
        self.assertIsNone(autonomous.selection(items(), records, 200000.), 'Pending work bounds admissions across days')
        for r in records:
            r['retry_at'] = 201000.
        self.assertIsNotNone(autonomous.selection(items(), records, 200000.), 'An external outage cannot block unrelated admissions')
        for r in records:
            r['job_id'] = 'active-job'
        self.assertIsNone(autonomous.selection(items(), records, 200000.))

    def test_no_invented_ephemeris_or_subthreshold_signal(self):
        for field, value in [('mes', 7.), ('depth_ppm', -1), ('epoch_btjd', None), ('duration_hours', 100.), ('period_days', math.nan)]:
            trial = items(1)
            trial[0][field] = value
            self.assertIsNone(autonomous.selection(trial, [], 100000.))
        trial = items(1)[0]
        manual = {'catalog_candidate': {'provenance': {'run': 'r', 'tceid': trial['tceid']}}}
        self.assertIsNone(autonomous.selection([trial], [manual], 100000.))


class IntegrationTests(fixture.Fixture):
    def test_different_runs_keep_separate_event_identities(self):
        manager = DiscoveryManager()
        item, raw = second_look.get(self.owner, self.items()[0]['id'])
        seed = second_look.seed(item, raw)
        first = investigations.create_seeded(manager, self.owner, seed)
        other = copy.deepcopy(seed)
        other['provenance']['run'] = 'different-run'
        second = investigations.create_seeded(manager, self.owner, other)
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(investigations.create_seeded(manager, self.owner, seed)['id'], first['id'])

    def test_a_shared_catalog_investigation_opens_for_any_account(self):
        manager = DiscoveryManager()
        survey.control(manager, SHARED_OWNER, 'start')
        item, raw = second_look.get(self.owner, self.items()[0]['id'])
        record = investigations.create_seeded(manager, SHARED_OWNER, second_look.seed(item, raw), automatic=True,
            selection={'policy': autonomous.VERSION, 'signal_id': item['id']})
        investigations.maintain(manager)
        record = investigations.read(SHARED_OWNER, record['id'])
        self.assertTrue(record['job_id'])
        shown = investigations.public_record(manager, self.owner, record, detail=True)
        self.assertEqual(shown['id'], record['id'], 'A SPOC-seeded job has no survey sector to look up')

    def test_monitor_does_no_numerical_work_for_unchanged_products(self):
        manager = DiscoveryManager()
        survey.control(manager, SHARED_OWNER, 'start')
        item, raw = second_look.get(self.owner, self.items()[0]['id'])
        seed = second_look.seed(item, raw)
        record = investigations.create_seeded(manager, SHARED_OWNER, seed, automatic=True,
            selection={'policy': autonomous.VERSION, 'signal_id': item['id']})
        investigations.maintain(manager)
        record = investigations.read(SHARED_OWNER, record['id'])
        job = manager.read(SHARED_OWNER, record['job_id'])
        folder = manager.directory(SHARED_OWNER, job['id'])
        atomic_json(folder / f"result-{item['tic']}.json", {'products': [{'uri': 'mast:old'}]})
        atomic_json(folder / 'investigation.json', {'state': 'needs_followup', 'retryable': False, 'issue': 'Need more data'})
        atomic_json(folder / 'job.json', {**job, 'state': 'complete'})
        investigations.maintain(manager)
        now = time.time()
        with patch('app.discovery.archive.host_products', return_value=[{'sequence_number': 1, 'dataURL': 'mast:old'}]):
            autonomous.monitor(manager, now)
        checked = investigations.read(SHARED_OWNER, record['id'])
        self.assertEqual((checked['state'], checked['monitor']['last_status']), ('needs_followup', 'unchanged'))
        with patch('app.discovery.archive.host_products', return_value=[{'sequence_number': 2, 'dataURL': 'mast:new'}]):
            autonomous.monitor(manager, now + 86401)
        changed = investigations.read(SHARED_OWNER, record['id'])
        self.assertEqual(changed['state'], 'queued')
        self.assertTrue(changed['refresh_inputs'])
        self.assertEqual(changed['history'], checked['history'])

    def test_shared_record_progresses_automatically_under_permanent_search_backlog(self):
        manager = DiscoveryManager()
        second_look._write_state(triage_version=second_look.TRIAGE_VERSION, loaded_at=time.time())
        survey.control(manager, SHARED_OWNER, 'start')
        with patch('app.discovery.ledger.job_count', return_value=100):
            self.assertTrue(autonomous.maintain(manager))
            self.assertTrue(investigations.maintain(manager))
        record = investigations.visible(SHARED_OWNER)[0]
        self.assertTrue(record['automatic'] and record['shared'])
        self.assertEqual(record['selection']['lane'], 'priority')
        job = manager.read(SHARED_OWNER, record['job_id'])
        self.assertEqual(job['operation'], 'investigate')
        self.assertEqual(job['source_type'], 'catalog')
        self.assertIsNone(job['source_job'])
        self.assertFalse(investigations.maintain(manager), 'One investigation at a time')
        restarted = DiscoveryManager()
        self.assertTrue(autonomous.maintain(restarted))
        self.assertEqual(len(investigations.visible(SHARED_OWNER)), 2)
        self.assertFalse(autonomous.maintain(DiscoveryManager()))
        self.assertEqual(len(investigations.visible(SHARED_OWNER)), 2)

    def test_global_pause_observation_priority_and_stale_policy(self):
        manager = DiscoveryManager()
        self.assertFalse(autonomous.maintain(manager))
        survey.control(manager, SHARED_OWNER, 'start')
        manager.blocked_by_observations = True
        self.assertFalse(autonomous.maintain(manager))
        manager.blocked_by_observations = False
        with patch.object(second_look, 'refresh') as refresh:
            self.assertFalse(autonomous.maintain(manager))
            refresh.assert_called_once()
        self.assertEqual(investigations.visible(SHARED_OWNER), [])

    def test_covariance_alert_and_intact_pair_reach_investigation(self):
        candidate = {'matches': [], 'vetting': {'status': 'concern'}, 'covariance_review': {
            'version': 'whole-native-GLS-review-v4-validation-preflight-20261025', 'alert': True}}
        self.assertTrue(investigations.eligible({}, candidate))
        candidate['covariance_review']['alert'] = False
        self.assertFalse(investigations.eligible({}, candidate))
        candidate.pop('covariance_review')
        candidate['vetting'] = {'status': 'not_evaluated', 'metrics': {'N_transit': 2, 'new_N_transit': 2, 'new_MES': 10.},
                                'thresholds': {'MES': 7.1}}
        self.assertTrue(investigations.eligible({}, candidate))
        candidate['vetting']['metrics']['new_N_transit'] = 1
        self.assertFalse(investigations.eligible({}, candidate))


class DecisionTests(unittest.TestCase):
    def test_windows_propagate_epoch_period_covariance(self):
        eph = {'period': 3., 'epoch': 2459000., 'duration': .1, 'covariance': [[1e-6, -1e-8], [-1e-8, 1e-8]]}
        value = decision.observing_windows(eph, 1000., now_bjd=2459030., limit=2)
        first = value['windows'][0]
        self.assertEqual(first['mid_bjd_tdb'], 2459030.)
        expected = np.sqrt(1e-6 - 20e-8 + 100e-8)
        self.assertAlmostEqual(first['timing_sigma_minutes'], expected * 1440)
        self.assertAlmostEqual(first['start_bjd_tdb'], 2459030. - .05 - 3 * expected)
        self.assertEqual(value['required_precision_on_depth_ppm'], 200.)
        invalid = decision.observing_windows({**eph, 'covariance': [[-1, 0], [0, 1]]}, 1000.)
        self.assertEqual(invalid['status'], 'not_evaluated')

    def test_unresolved_neighbor_cannot_become_supported(self):
        from app.discovery.investigation_science import summarize
        candidate = {'rank': 1, 'matches': [], 'vetting': {'status': 'clear', 'checks': []}}
        result = {'known': {'checks': [{'source': 'TOI', 'status': 'checked'}]}, 'products': []}
        archive = {'rows': [{'key': 'nearby', 'label': 'Nearby stars', 'status': 'not_evaluated', 'finding': 'Uncleared neighbor.'}]}
        value = summarize(result, candidate, {'status': 'clear', 'finding': 'On target'}, {}, archive)
        self.assertEqual((value['state'], value['science_state']), ('needs_followup', 'source_unresolved'))
        self.assertFalse(value['novelty_verified'] or value['planet_validated'])
        self.assertTrue(value['next_actions'])


if __name__ == '__main__':
    unittest.main()
