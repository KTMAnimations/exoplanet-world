import json
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.discovery import second_look as sl
from app.discovery.archive import ArchiveError
from app.discovery.manager import DiscoveryManager

COLUMNS = ('tceid', 'ticid', 'tce_plnt_num', 'tce_period', 'tce_period_err', 'tce_time0bt', 'tce_time0bt_err',
           'tce_duration', 'tce_duration_err', 'tce_depth', 'tce_max_mult_ev', 'tce_num_transits', 'tce_prad', 'tce_ror',
           'tce_ws_maxmes', 'tce_albedo_stat', 'tce_bin_oedp_stat', 'tce_dicco_msky', 'tce_dicco_msky_err',
           'tce_hap_stat', 'tce_cap_stat', 'tce_full_conv', 'tce_sradius')
PLANET = dict(tce_period_err=.0001, tce_time0bt=1400.5, tce_time0bt_err=.001, tce_duration=3., tce_duration_err=.1,
              tce_depth=1500., tce_max_mult_ev=25., tce_num_transits=8, tce_prad=3., tce_ror=.04, tce_ws_maxmes=2.,
              tce_albedo_stat=0., tce_bin_oedp_stat=.5, tce_dicco_msky=2., tce_dicco_msky_err=1.5, tce_hap_stat=1.,
              tce_cap_stat=6., tce_full_conv='True', tce_sradius=1.)


def row(tic, number, period, **changes):
    values = {**PLANET, 'tceid': f'{int(tic):011d}-{number:02d}', 'ticid': tic, 'tce_plnt_num': number,
              'tce_period': period, **changes}
    return values


def table(rows):
    lines = ['#Select Statistics Per TCE From the Data Validation XML Files', ','.join(COLUMNS)]
    lines += [','.join(str(r.get(c, '')) for c in COLUMNS) for r in rows]
    return '\n'.join(lines).encode()


def tois(rows):
    return ('tid,toi,tfopwg_disp,pl_orbper,toi_created\n' + '\n'.join(
        f'{tic},{toi},{disp},{period},2024-01-01' for tic, toi, disp, period in rows)).encode()


class TriageTests(unittest.TestCase):
    def test_each_rule_uses_only_published_statistics(self):
        self.assertEqual(sl.triage(row(1, 1, 3.)), {'tags': [], 'hidden': False, 'category': 0})
        cases = {
            'hot-secondary': dict(tce_ws_maxmes=9., tce_albedo_stat=4.),
            'ghost': dict(tce_hap_stat=8., tce_cap_stat=2.),
            'too-large': dict(tce_prad=25.),
            'secondary': dict(tce_ws_maxmes=9.),
            'odd-even': dict(tce_bin_oedp_stat=5.),
            'v-shaped': dict(tce_ror=.4),
            'offset': dict(tce_dicco_msky=12., tce_dicco_msky_err=2.),
            'unconverged': dict(tce_full_conv='False'),
            'two-transits': dict(tce_num_transits=2),
            'near-threshold': dict(tce_max_mult_ev=8.),
            'evolved-host': dict(tce_sradius=5.),
            'short-period': {},
        }
        for tag, change in cases.items():
            with self.subTest(tag=tag):
                result = sl.triage(row(1, 1, .3 if tag == 'short-period' else 3., **change))
                self.assertIn(tag, result['tags'])
                kind = next(r['kind'] for r in sl.RULES if r['id'] == tag)
                self.assertEqual(result['hidden'], kind == 'hide')
        self.assertIn('toi-host', sl.triage(row(1, 1, 3.), toi_host=True)['tags'])
        self.assertEqual(sl.triage(row(1, 1, 3.), binary_host=True)['category'], 2)

    def test_offsets_need_significance_beyond_the_tess_systematic_floor(self):
        self.assertNotIn('offset', sl.triage(row(1, 1, 3., tce_dicco_msky=6., tce_dicco_msky_err=1.))['tags'])
        self.assertNotIn('offset', sl.triage(row(1, 1, 3., tce_dicco_msky=12., tce_dicco_msky_err=5.))['tags'])
        self.assertNotIn('offset', sl.triage(row(1, 1, 3., tce_dicco_msky=40., tce_dicco_msky_err=-1))['tags'],
                         'An unavailable error never makes an offset significant')
        far = sl.triage(row(1, 1, 3., tce_dicco_msky=40., tce_dicco_msky_err=2.))
        self.assertFalse(far['hidden'], 'A far offset alone is only a flag')
        binary = sl.triage(row(1, 1, 3., tce_dicco_msky=40., tce_dicco_msky_err=2., tce_bin_oedp_stat=5.))
        self.assertIn('far-offset-binary', binary['tags'])
        self.assertTrue(binary['hidden'])

    def test_missing_values_never_trigger_a_rule(self):
        blank = {key: '' for key in COLUMNS}
        blank.update(tceid='00000000001-01', ticid='1', tce_period='3')
        result = sl.triage(blank)
        self.assertFalse(result['hidden'])
        self.assertEqual(set(result['tags']) - {'two-transits', 'near-threshold'}, set())


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict('os.environ', {'EXORELAY_WORK_ROOT': self.tmp.name})
        self.env.start()
        self.owner = str(uuid4())
        self.rows = [
            row(100, 1, 3.),                                   # matched to a confirmed TOI
            row(101, 1, 2.),                                   # half-period alias of a TOI
            row(102, 1, 5.), row(102, 2, 11.),                 # second signal on a TOI host
            row(103, 1, 1.5, tce_ws_maxmes=10., tce_albedo_stat=5.), row(103, 2, 4.2),  # binary star
            row(104, 1, 6., tce_max_mult_ev=40.), row(105, 1, 7., tce_max_mult_ev=15.),  # clean
            row(106, 1, .3),                                   # short period
            row(107, 1, 9., tce_prad=40.),                     # too large: hidden
        ]
        self.tois = tois([(100, '900.01', 'CP', 3.0001), (101, '901.01', 'FP', 4.), (102, '902.01', 'PC', 5.)])
        sl.build([('run-a', table(self.rows))], self.tois, sl.folder() / 'signals.sqlite3')
        sl._write_state(state='ready', loaded_at=1.0, sources=[{'run': 'run-a', 'url': 'https://example.test/tce.csv', 'sha256': 'a' * 64}])

    def tearDown(self):
        self.env.stop(); self.tmp.cleanup()

    def items(self, **kw):
        return sl.page(self.owner, **kw)['items']


class SecondLookTests(Fixture):
    def test_matching_counts_and_validation(self):
        counts, validation = sl.build([('run-a', table(self.rows))], self.tois, sl.folder() / 'rebuild.sqlite3')
        self.assertEqual(counts['tces'], 10)
        self.assertEqual(counts['toi_matched'], 3, 'Exact, half-period and the TOI host\'s own period')
        self.assertEqual(counts['rejected'], 7)
        planets = sum(v['planets'] for v in validation.values())
        false_positives = sum(v['false_positives'] for v in validation.values())
        self.assertEqual((planets, false_positives), (1, 1))

    def test_queue_order_tags_and_hidden_signals(self):
        queue = self.items()
        names = [f'{i["tic"]}.{i["planet"]}' for i in queue]
        self.assertEqual(names[:2], ['104.1', '105.1'], 'Clean signals first, strongest first')
        self.assertNotIn('107.1', names, 'Hidden signals are excluded by default')
        self.assertIn('107.1', [f'{i["tic"]}.{i["planet"]}' for i in self.items(hidden=True)])
        self.assertNotIn('100.1', names + [f'{i["tic"]}.{i["planet"]}' for i in self.items(hidden=True)], 'TOIs never enter the queue')
        by_name = {f'{i["tic"]}.{i["planet"]}': i for i in self.items(hidden=True)}
        self.assertIn('toi-host', by_name['102.2']['tags'])
        self.assertIn('binary-host', by_name['103.2']['tags'])
        self.assertIn('short-period', by_name['106.1']['tags'])
        self.assertEqual([i['tic'] for i in self.items(tag='toi-host')], ['102'])
        with self.assertRaises(ValueError):
            sl.page(self.owner, tag='not-a-rule')

    def test_pages_are_bounded(self):
        many = [row(200 + i, 1, 3. + i * .01) for i in range(sl.PAGE_SIZE + 5)]
        sl.build([('run-a', table(many))], tois([]), sl.folder() / 'signals.sqlite3')
        first, second = sl.page(self.owner, 1), sl.page(self.owner, 2)
        self.assertEqual((len(first['items']), first['has_more']), (sl.PAGE_SIZE, True))
        self.assertEqual((len(second['items']), second['has_more']), (5, False))
        self.assertFalse({i['id'] for i in first['items']} & {i['id'] for i in second['items']})

    def test_decisions_are_per_account_and_reversible(self):
        target = self.items()[0]
        with self.assertRaisesRegex(ValueError, 'reason'):
            sl.decide(None, self.owner, target['id'], 'dismiss')
        dismissed = sl.decide(None, self.owner, target['id'], 'dismiss', 'systematics', 'Momentum dump')
        self.assertEqual(dismissed['decision']['decision'], 'dismiss')
        self.assertNotIn(target['id'], [i['id'] for i in self.items()])
        self.assertEqual([i['id'] for i in self.items(review='dismissed')], [target['id']])
        self.assertIn(target['id'], [i['id'] for i in sl.page(str(uuid4()))['items']], 'Another reviewer still sees it')
        self.assertEqual(sl.status(self.owner)['reviewed'], {'investigate': 0, 'dismiss': 1})
        sl.decide(None, self.owner, target['id'], 'reset')
        self.assertIn(target['id'], [i['id'] for i in self.items()])
        with self.assertRaisesRegex(ValueError, 'notes'):
            sl.decide(None, self.owner, target['id'], 'dismiss', 'other', 'x' * 2001)

    def test_investigate_creates_a_private_spoc_seeded_investigation(self):
        manager = DiscoveryManager()
        target = next(i for i in self.items() if i['tic'] == '104')
        first = sl.decide(manager, self.owner, target['id'], 'investigate')
        again = sl.decide(manager, self.owner, target['id'], 'investigate')
        self.assertEqual(first['investigation']['id'], again['investigation']['id'], 'Repeated clicks reuse one investigation')
        self.assertEqual(first['decision']['investigation_id'], first['investigation']['id'])
        from app.discovery import investigations as inv
        record = inv.read(self.owner, first['investigation']['id'])
        seed = record['catalog_candidate']
        self.assertEqual((seed['source'], seed['disposition'], seed['name']), ('TCE', 'TCE', 'TIC 104.01'))
        self.assertEqual(record['catalog_class'], 'unmatched')
        self.assertAlmostEqual(seed['epoch_bjd_tdb'], 2458400.5)
        self.assertEqual(seed['provenance']['tceid'], target['tceid'])
        self.assertEqual(seed['provenance']['csv_sha256'], 'a' * 64)
        self.assertEqual(seed['missing'], [])
        matched = sl.signal_id('run-a', '00000000100-01')
        with self.assertRaisesRegex(ValueError, 'already a TOI'):
            sl.decide(manager, self.owner, matched, 'investigate')

    def test_seed_rejects_impossible_durations_and_unavailable_errors(self):
        target = next(i for i in self.items() if i['tic'] == '105')
        item, raw = sl.get(self.owner, target['id'])
        raw = {**raw, 'tce_period_err': '-1'}
        item = {**item, 'duration_hours': 24 * item['period_days'] + 1}
        seed = sl.seed(item, raw)
        self.assertIsNone(seed['period_error_days'])
        self.assertIsNone(seed['duration_hours'])
        self.assertIn('duration_hours', seed['missing'])

    def test_load_records_sources_and_failures_keep_the_previous_index(self):
        def fetch(url, **kwargs):
            return table(self.rows) if url.endswith('.csv') else self.tois
        with patch.object(sl, 'request_bytes', side_effect=fetch):
            done = sl.load()
        self.assertEqual(done['state'], 'ready')
        self.assertEqual(done['counts']['rejected'], 7)
        self.assertEqual(len(done['sources']), len(sl.TCE_RUNS))
        self.assertTrue((sl.folder() / 'sources' / f'{done["sources"][0]["sha256"]}.csv').exists())
        with patch.object(sl, 'request_bytes', side_effect=ArchiveError('MAST unavailable')):
            failed = sl.load()
        self.assertEqual(failed['state'], 'ready', 'The previous complete index stays usable')
        self.assertIn('MAST unavailable', failed['message'])
        self.assertEqual(len(self.items()), 5)

    def test_reloads_wait_after_the_last_attempt(self):
        started = []
        class Thread:
            alive = False
            def __init__(self, **kwargs): pass
            def start(self): started.append(self); self.alive = True
            def is_alive(self): return self.alive
        sl._write_state(state='ready', message='', attempted_at=time.time() - 120)
        with patch.object(sl, '_thread', None), patch.object(sl.threading, 'Thread', Thread):
            with self.assertRaisesRegex(ValueError, 'Reload again in 58 minutes'):
                sl.refresh()
            sl._write_state(message='Could not load the published lists: MAST unavailable')
            self.assertEqual(sl.refresh()['state'], 'loading', 'A failed load can be retried after a minute')
            self.assertEqual(sl.refresh()['state'], 'loading', 'A load in progress is not started twice')
            self.assertEqual(len(started), 1)
            started[0].alive = False
            sl._write_state(state='failed')
            with self.assertRaisesRegex(ValueError, 'Reload again in 1 minute[.]'):
                sl.refresh()

    def test_an_interrupted_load_does_not_stay_loading(self):
        sl._write_state(state='loading')
        with patch.object(sl, '_thread', None):
            self.assertEqual(sl.state()['state'], 'ready')

    def test_first_load_requires_the_lists(self):
        (sl.folder() / 'signals.sqlite3').unlink()
        with self.assertRaisesRegex(ValueError, 'Load'):
            sl.page(self.owner)


class SecondLookApiTests(Fixture):
    def client(self):
        from fastapi import FastAPI, Header, HTTPException
        from fastapi.testclient import TestClient
        from app.discovery.api import router
        def authorize(authorization: str = Header(default='')):
            if authorization != 'Bearer test':
                raise HTTPException(401)
        app = FastAPI(); app.include_router(router(DiscoveryManager(), authorize))
        return TestClient(app, headers={'Authorization': 'Bearer test'})

    def test_routes_are_authenticated_validated_and_account_scoped(self):
        client, base = self.client(), f'/discovery/{self.owner}/second-look'
        self.assertEqual(client.get(base, headers={'Authorization': 'Bearer wrong'}).status_code, 401)
        status = client.get(base).json()
        self.assertEqual(status['state'], 'ready')
        self.assertEqual({r['id'] for r in status['rules']}, sl.RULE_IDS)
        listing = client.get(f'{base}/signals', params={'tag': 'toi-host'}).json()
        self.assertEqual([i['tic'] for i in listing['items']], ['102'])
        self.assertEqual(client.get(f'{base}/signals', params={'tag': 'nope'}).status_code, 422)
        self.assertEqual(client.get(f'{base}/signals', params={'review': 'nope'}).status_code, 422)
        target = listing['items'][0]['id']
        detail = client.get(f'{base}/signals/{target}').json()
        self.assertEqual(detail['statistics']['tce_cap_stat'], '6.0')
        self.assertNotIn('row', detail)
        self.assertEqual(client.get(f'{base}/signals/{uuid4()}').status_code, 404)
        self.assertEqual(client.post(f'{base}/signals/{target}', json={'action': 'dismiss'}).status_code, 422)
        self.assertEqual(client.post(f'{base}/signals/{target}', json={'action': 'dismiss', 'reason': 'made-up'}).status_code, 422)
        self.assertEqual(client.post(f'{base}/signals/{target}', json={'action': 'dismiss', 'reason': 'systematics', 'period': 1}).status_code, 422,
                         'Clients cannot supply scientific values')
        done = client.post(f'{base}/signals/{target}', json={'action': 'dismiss', 'reason': 'systematics'}).json()
        self.assertEqual(done['decision']['reason'], 'systematics')
        other = f'/discovery/{uuid4()}/second-look/signals'
        self.assertIn(target, [i['id'] for i in client.get(other).json()['items']], 'Decisions stay with the reviewer')
        self.assertEqual(client.post(base, json={'action': 'delete'}).status_code, 422)


class SpocIdentityTests(unittest.TestCase):
    def test_spoc_detections_are_not_prior_reports_but_real_matches_remain(self):
        from app.discovery.catalog_candidates import retain_identity
        result = {'candidate_source': {'source': 'TCE', 'name': 'TIC 1.01'}, 'known': {'signals': []}}
        candidate = {'matches': [{'source': 'TCE', 'name': 'TCE 1.1'}, {'source': 'TOI', 'name': 'TOI-5.01', 'disposition': 'PC'}]}
        retain_identity(result, candidate)
        self.assertEqual([m['source'] for m in candidate['matches']], ['TOI'])
        self.assertEqual([m['source'] for m in candidate['period_matches']], ['TCE'])
        toi = {'candidate_source': {'name': 'TOI-5.01', 'disposition': 'PC'}, 'known': {'signals': []}}
        selected = {'matches': [{'source': 'TOI', 'name': 'TOI-6.01'}]}
        retain_identity(toi, selected)
        self.assertEqual(selected['matches'][0]['name'], 'TOI-5.01', 'TOI seeds keep their own identity')


if __name__ == '__main__':
    unittest.main()
