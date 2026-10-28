"""Investigation promotion retains science while yielding the shared queue."""
import copy
import hashlib
from pathlib import Path
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import numpy as np

from app.discovery import investigations as inv
import test_investigations as fixtures


class InvestigationScheduling(unittest.TestCase):
    def test_clicking_an_automatic_signal_promotes_it_without_duplicating_work(self):
        from app.discovery import survey
        from app.discovery.manager import SHARED_OWNER
        first, second = self.fixture.seed(), self.fixture.seed()
        automatic = inv.create(self.manager, SHARED_OWNER, first['id'], '123', 1, automatic=True)
        clicked = inv.create(self.manager, SHARED_OWNER, second['id'], '123', 1, automatic=True)
        requested = inv.create(self.manager, self.fixture.a, second['id'], '123', 1)
        self.assertEqual(clicked['id'], requested['id'])
        self.assertTrue(requested['automatic'], 'Keep the original automatic provenance')
        self.assertEqual(inv.queue_positions()[clicked['id']], 1)
        survey.control(self.manager, SHARED_OWNER, 'start')
        self.assertTrue(inv.maintain(self.manager))
        self.assertEqual(inv.read(SHARED_OWNER, clicked['id'])['attempts'], 1)
        self.assertEqual(inv.read(SHARED_OWNER, automatic['id'])['attempts'], 0)
        self.assertTrue(inv.maintain(self.manager))
        self.assertFalse(inv.maintain(self.manager))
        self.assertEqual(inv.read(SHARED_OWNER, clicked['id'])['attempts'], 1)

    def test_withdrawing_the_last_request_restores_automatic_priority(self):
        from app.discovery.manager import SHARED_OWNER
        parent = self.fixture.seed()
        record = inv.create(self.manager, SHARED_OWNER, parent['id'], '123', 1, automatic=True)
        for owner in (self.fixture.a, self.fixture.b):
            inv.create(self.manager, owner, parent['id'], '123', 1)
        inv.withdraw(self.manager, self.fixture.a, record['id'])
        self.assertTrue(inv.is_requested(inv.read(SHARED_OWNER, record['id'])))
        inv.withdraw(self.manager, self.fixture.b, record['id'])
        self.assertFalse(inv.is_requested(inv.read(SHARED_OWNER, record['id'])))

    def test_investigation_admission_respects_a_single_worker_and_pause(self):
        from app.discovery import survey
        from app.discovery.manager import SHARED_OWNER
        self.manager.worker_count = 1
        for _ in range(3):
            inv.create(self.manager, SHARED_OWNER, self.fixture.seed()['id'], '123', 1, automatic=True)
        self.assertFalse(inv.maintain(self.manager))
        survey.control(self.manager, SHARED_OWNER, 'start')
        self.assertTrue(inv.maintain(self.manager))
        self.assertFalse(inv.maintain(self.manager))

    def test_details_dependency_does_not_block_an_investigation_with_ready_photons(self):
        from app.discovery import survey
        from app.discovery.archive import atomic_json
        from app.discovery.manager import SHARED_OWNER
        from app.discovery.retention import DetailsPending
        first, second = self.fixture.seed(), self.fixture.seed()
        waiting = inv.create(self.manager, SHARED_OWNER, first['id'], '123', 1, automatic=True)
        ready = inv.create(self.manager, SHARED_OWNER, second['id'], '123', 1, automatic=True)
        waiting['priority'] = {'covariance_alert': True, 'review_score': 100.}
        atomic_json(inv.path_for(SHARED_OWNER, waiting['id']), waiting)
        survey.control(self.manager, SHARED_OWNER, 'start')
        create = self.manager.create
        def dependency(owner, request):
            if request.get('operation') == 'investigate' and request.get('source_job') == first['id']:
                raise DetailsPending('Details rebuilding')
            return create(owner, request)
        with patch.object(self.manager, 'create', side_effect=dependency), self.assertLogs(level='WARNING'):
            self.assertTrue(inv.maintain(self.manager))
        self.assertEqual(inv.read(SHARED_OWNER, waiting['id'])['pause_reason'], 'queue')
        self.assertIsNotNone(inv.read(SHARED_OWNER, ready['id'])['job_id'])

    def test_covariance_duplicate_fits_route_once_but_aliases_and_other_phases_remain(self):
        from app.discovery.covariance.policy import VERSION
        result = copy.deepcopy(self.fixture.result)
        base = {**self.fixture.candidate, 'covariance_review': {'version': VERSION, 'origin': 'covariance',
                  'alert': True, 'source_sectors': [1]}, 'vetting': {'status': 'not_evaluated'}}
        result['candidates'] = [{**base, 'rank': 1, 'epoch_btjd': 1400.},
                                 {**base, 'rank': 2, 'epoch_btjd': 1400.00001},
                                 {**base, 'rank': 3, 'period_days': 1.5},
                                 {**base, 'rank': 4, 'epoch_btjd': 1401.},
                                 {**base, 'rank': 5, 'analysis_lane': 'baseline', 'vetting': {'status': 'concern'},
                                  'covariance_review': {**base['covariance_review'], 'origin': 'native'}}]
        job = self.fixture.seed(result=result)
        directory = self.manager.directory(job['owner'], job['id'])
        np.savetxt(directory / 'curve-123.csv', np.arange(1390, 1420, .01)[:, None],
                   header='time_btjd', comments='', delimiter=',')
        candidates = inv.automatic_candidates(directory, result)
        self.assertEqual([(c['rank'], c.get('_related_ranks')) for c in candidates],
                         [(1, [1, 2, 5]), (3, [3]), (4, [4])])
        self.assertTrue(all('_related_ranks' not in c for c in result['candidates']))
        inv.scan_completed(self.manager)
        records = inv.visible(job['owner'])
        self.assertEqual({r['rank'] for r in records}, {1, 3, 4})
        self.assertEqual(next(r for r in records if r['rank'] == 1)['related_ranks'], [1, 2, 5])
        result['candidates'][-1]['vetting'] = {'status': 'clear'}
        grouped = inv.automatic_candidates(directory, result)
        self.assertEqual(grouped[0]['rank'], 5, 'Choose one complete assessment, without combining its checks with another fit')

    def test_priority_keeps_manual_work_first_and_oldest_automatic_exploration(self):
        manual = {'id': 'm', 'automatic': False, 'created_at': 5}
        oldest = {'id': 'o', 'automatic': True, 'created_at': 1}
        signal = {'id': 's', 'automatic': True, 'created_at': 3,
                  'priority': {'covariance_alert': True, 'review_score': 2.}}
        clear = {'id': 'c', 'automatic': True, 'created_at': 2, 'priority': {'flux_status': 'clear'}}
        rows = [oldest, clear, signal, manual]
        self.assertEqual([r['id'] for r in sorted(rows, key=inv.admission_key)], ['m', 's', 'c', 'o'])
        self.assertEqual([r['id'] for r in sorted(rows, key=lambda r: inv.admission_key(r, True))], ['m', 'o', 'c', 's'])

    def test_automatic_signals_no_catalog_lists_go_before_known_candidates(self):
        known = {'id': 'k', 'automatic': True, 'created_at': 1, 'catalog_class': 'unresolved',
                 'priority': {'covariance_alert': True, 'review_score': 9.}}
        new = {'id': 'n', 'automatic': True, 'created_at': 2, 'catalog_class': 'unmatched'}
        manual = {'id': 'm', 'automatic': False, 'created_at': 3, 'catalog_class': 'unresolved'}
        planet = {'id': 'p', 'automatic': True, 'created_at': 0, 'catalog_class': 'confirmed', 'priority': {'covariance_alert': True, 'review_score': 9.}}
        self.assertEqual([r['id'] for r in sorted([planet, known, new, manual], key=inv.admission_key)], ['m', 'n', 'k', 'p'])
        self.assertEqual([r['id'] for r in sorted([planet, known, new, manual], key=lambda r: inv.admission_key(r, True))], ['m', 'p', 'k', 'n'])

    def test_known_planets_leave_the_automatic_queue_and_finished_ones_rerun(self):
        from app.discovery import survey
        from app.discovery.archive import atomic_json
        from app.discovery.manager import SHARED_OWNER
        planet = {'source': 'TOI', 'name': 'TOI 261.01', 'disposition': 'CP', 'harmonic': 1., 'match_policy': 'ephemeris-identity-2',
                  'match_confidence': 'ephemeris_candidate', 'identity_confirmed': False}
        result = copy.deepcopy(self.fixture.result)
        result['candidates'] = [{**self.fixture.candidate, 'rank': rank, 'matches': [planet]} for rank in (1, 2, 3)]
        job = self.fixture.seed(result=result)
        self.assertIsNone(inv.create(self.manager, SHARED_OWNER, job['id'], '123', 1, automatic=True))
        # Records saved under the earlier policy called these known candidates.
        records = {}
        for rank, state, history, automatic in ((1, 'queued', [], True), (2, 'ready', [{'job_id': 'old'}], True), (3, 'needs_followup', [{'job_id': 'old'}], False)):
            record = inv.create(self.manager, SHARED_OWNER, job['id'], '123', rank)
            record.update(state=state, history=history, automatic=automatic, catalog_class='unresolved')
            for key in ('catalog_match', 'catalog_version', 'removed'):
                record.pop(key, None)
            atomic_json(inv.path_for(SHARED_OWNER, record['id']), record)
            records[rank] = record['id']
        inv._reclassified = False
        inv.reclassify(self.manager)
        self.assertFalse(inv.path_for(SHARED_OWNER, records[1]).exists(), 'Never run, and create() now refuses it')
        rerun = inv.read(SHARED_OWNER, records[2])
        self.assertEqual((rerun['state'], rerun['catalog_class'], rerun['catalog_match']['name']), ('queued', 'confirmed', 'TOI 261.01'))
        manual = inv.read(SHARED_OWNER, records[3])
        self.assertEqual((manual['state'], manual['catalog_class']), ('needs_followup', 'confirmed'))
        # The survey's cached grouping moves the same signal to catalog matches.
        path = survey.directory(SHARED_OWNER) / 'entries' / f"{survey.entry_key('123', 1)}.json"
        atomic_json(path, {'tic': '123', 'sector': 1, 'job_id': job['id'], 'state': 'complete', 'signals': [
            {'tic': '123', 'rank': 1, 'status': 'known', 'catalog_status': 'checked', 'catalog_class': 'unresolved', 'followup_eligible': True}]})
        self.assertEqual(survey.read_entry(path)['signals'][0]['group'], 'incomplete')
        survey._entries_reclassified = False
        survey.reclassify_entries(self.manager, inv.time.monotonic() + 5)
        self.assertEqual(survey.read_entry(path)['signals'][0]['group'], 'reported')

    def test_undoing_investigate_withdraws_an_unstarted_request_but_keeps_a_report(self):
        from app.discovery.archive import atomic_json
        from app.discovery.manager import SHARED_OWNER
        job = self.fixture.seed()
        record = inv.create(self.manager, self.fixture.a, job['id'], '123', 1)
        self.assertTrue(inv.withdraw(self.manager, self.fixture.a, record['id'])['withdrawn'])
        self.assertFalse(inv.path_for(SHARED_OWNER, record['id']).exists(), 'Nobody else asked for it and it never ran')
        record = inv.create(self.manager, self.fixture.a, job['id'], '123', 1)
        atomic_json(inv.path_for(SHARED_OWNER, record['id']), {**inv.read(SHARED_OWNER, record['id']), 'history': [{'job_id': 'done'}]})
        self.assertFalse(inv.withdraw(self.manager, self.fixture.a, record['id'])['withdrawn'])
        self.assertTrue(inv.path_for(SHARED_OWNER, record['id']).exists(), 'A finished report stays')
        seed = {'name': 'TIC 9.01', 'tic': '9', 'source': 'TCE', 'period_days': 3., 'disposition': 'TCE', 'missing': [],
                'provenance': {'run': 'r', 'tceid': '9', 'checked_at': 1.}}
        private = inv.create_seeded(self.manager, self.fixture.a, seed)
        self.assertTrue(inv.withdraw(self.manager, self.fixture.a, private['id'])['withdrawn'])
        self.assertFalse(inv.path_for(self.fixture.a, private['id']).exists())

    def test_retired_second_look_records_remain_after_catalog_reclassification(self):
        from app.discovery.archive import atomic_json
        from app.discovery.manager import SHARED_OWNER
        seed = {'name': 'TIC 150101799.01', 'tic': '150101799', 'source': 'TCE', 'period_days': .78864, 'disposition': 'TCE', 'missing': [],
                'provenance': {'run': 'r', 'tceid': '1', 'checked_at': 1.}}
        record = inv.create_seeded(self.manager, SHARED_OWNER, seed, automatic=True)
        stored = inv.read(SHARED_OWNER, record['id'])
        stored.pop('catalog_version', None)
        atomic_json(inv.path_for(SHARED_OWNER, record['id']), stored)
        binary = {'catalog': 'TESS EB catalog', 'period_days': 1.577227, 'period_ratio': 2, 'url': 'u'}
        inv._reclassified = False
        with patch('app.discovery.hunt.catalogued_binary', return_value=binary):
            inv.reclassify(self.manager)
        self.assertTrue(inv.path_for(SHARED_OWNER, record['id']).exists(), 'Retirement keeps the original record and evidence')
        self.assertNotIn(record['id'], inv.queue_positions())

    def test_a_search_rewritten_in_place_requeues_its_investigation_with_the_new_hash(self):
        import hashlib
        from app.discovery.archive import atomic_json
        from app.discovery.manager import SHARED_OWNER
        job = self.fixture.seed()
        record = inv.create(self.manager, SHARED_OWNER, job['id'], '123', 1, automatic=True)
        failed = {**inv.read(SHARED_OWNER, record['id']), 'state': 'needs_followup', 'attempts': 3, 'message': 'Checks could not finish. Contact support.'}
        atomic_json(inv.path_for(SHARED_OWNER, record['id']), failed)
        path = self.manager.directory(SHARED_OWNER, job['id']) / 'result-123.json'
        atomic_json(path, {**self.fixture.result, 'figures_added': True})  # a later stage of the same search
        inv.create(self.manager, SHARED_OWNER, job['id'], '123', 1, automatic=True)
        current = inv.read(SHARED_OWNER, record['id'])
        self.assertEqual(current['source_hash'], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual((current['state'], current['attempts']), ('queued', 0))

    def test_the_queue_lists_investigations_in_the_order_they_start(self):
        from app.discovery.archive import atomic_json, root
        from app.discovery.manager import SHARED_OWNER
        result = copy.deepcopy(self.fixture.result)
        result['candidates'] = [{**self.fixture.candidate, 'rank': rank} for rank in range(1, 7)]
        job = self.fixture.seed(result=result)
        layout = {1: ('manual', False, 'unresolved', 30, {}), 2: ('new', True, 'unmatched', 20, {}),
                  3: ('old', True, 'unresolved', 1, {}), 4: ('known', True, 'unresolved', 10, {}),
                  5: ('retry', True, 'unmatched', 2, {'retry_at': inv.time.time() + 600}), 6: ('running', True, 'unmatched', 3, {'job_id': 'j'})}
        ids = {}
        for rank, (name, automatic, kind, created, extra) in layout.items():
            record = inv.create(self.manager, SHARED_OWNER, job['id'], '123', rank, automatic=False)
            record.update(automatic=automatic, catalog_class=kind, created_at=created, **extra)
            record.pop('removed', None)
            atomic_json(inv.path_for(SHARED_OWNER, record['id']), record)
            ids[record['id']] = name
        atomic_json(root() / 'investigation-scheduler.json', {'admissions': 9, 'automatic_admissions': 2})
        # Turn 3 ranks (a signal no catalog lists first), turn 4 takes the oldest, turn 5 ranks again.
        self.assertEqual({ids[k]: v for k, v in inv.queue_positions().items()}, {'manual': 1, 'new': 2, 'old': 3, 'known': 4})
        with patch.object(inv, 'requested', return_value=False), patch.object(inv, 'public_record', side_effect=lambda m, o, r: dict(r)):
            items = inv.listing(self.manager, SHARED_OWNER, group='active')['items']
        self.assertEqual([(ids[i['id']], i.get('queue_position')) for i in items],
                         [('running', None), ('manual', 1), ('new', 2), ('old', 3), ('known', 4), ('retry', None)])

    def setUp(self):
        self.fixture = fixtures.InvestigationTests(methodName='runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.manager = self.fixture.manager

    def test_all_candidates_share_one_parse_and_keep_identical_source_identity(self):
        result = copy.deepcopy(self.fixture.result)
        result['candidates'] = [{**self.fixture.candidate, 'rank': rank,
            'vetting': {'status': 'clear' if rank % 2 else 'concern', 'checks': []}}
            for rank in range(1, 7)]
        job = self.fixture.seed(result=result)
        path = self.manager.directory(job['owner'], job['id']) / 'result-123.json'
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        read_bytes, reads = Path.read_bytes, []
        def read(item):
            if item == path: reads.append(item)
            return read_bytes(item)
        with patch.object(Path, 'read_bytes', read):
            inv.scan_completed(self.manager)
        self.assertEqual(len(reads), 1)
        records = inv.visible(job['owner'])
        self.assertEqual({r['rank'] for r in records}, {1, 3, 5})
        self.assertTrue(all(r['source_hash'] == digest and r['source_job'] == job['id'] for r in records))

    def test_slow_history_scan_yields_and_resumes_without_skipping_searches(self):
        jobs = [self.fixture.seed() for _ in range(3)]
        clock, visited = [0.], []
        original = inv.source_result
        def slow(*args):
            visited.append(args[2])
            clock[0] += .3
            return original(*args)
        def queue_available():
            acquired = self.manager.lock.acquire(timeout=.1)
            if acquired: self.manager.lock.release()
            return acquired
        with patch.object(inv.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(inv, 'source_result', side_effect=slow), ThreadPoolExecutor(1) as foreground:
            for count in range(1, 4):
                inv.scan_completed(self.manager)
                self.assertEqual(len(visited), count, 'A history batch exceeded its time allowance')
                # Other work can use the queue between bounded batches.
                self.assertTrue(foreground.submit(queue_available).result(1))
        self.assertEqual(set(visited), {job['id'] for job in jobs})
        self.assertEqual(len(inv.visible(jobs[0]['owner'])), 3)


if __name__ == '__main__': unittest.main()
