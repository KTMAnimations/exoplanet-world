import json
import time
from pathlib import Path
import sqlite3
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
    return ('tid,toi,tfopwg_disp,pl_orbper,toi_created,ra,dec\n' + '\n'.join(
        f'{tic},{toi},{disp},{period},2024-01-01,{ra},{dec}' for tic, toi, disp, period, *at in rows
        for ra, dec in [at or ('', '')])).encode()


def planets(rows):
    return ('pl_name,tic_id,ra,dec,pl_orbper\n' + '\n'.join(
        f'{name},TIC {tic},{ra},{dec},{period}' for name, tic, ra, dec, period in rows)).encode()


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
        self.assertFalse(sl.triage(row(1, 1, 3.), known_neighbor=True)['hidden'])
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
        self.assertIn('107.1', names, 'A single-star fitted radius must not hide a possible binary-host companion')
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
        with self.assertRaisesRegex(ValueError, 'Already a TOI'):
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

    def test_known_signals_on_nearby_stars_and_known_planets_are_matched_by_position(self):
        rows = [row(200, 1, 3.40926), row(201, 1, 6.8186), row(202, 1, 3.40926), row(203, 1, 12.), row(204, 1, 8.), row(205, 1, 4.5)]
        located = {'200': [123.3922, -1.9828], '201': [123.3922, -1.9828 + 100 / 3600], '202': [123.3922, -1.9828 + 200 / 3600],
                   '203': [10., 10.], '204': [11., 11.], '205': [20., 20.]}
        known = tois([(300, '966.01', 'KP', 3.4091568, 123.3922, -1.98135), (301, '990.01', 'FP', 4.5, 20., 20.002)])
        confirmed = planets([('Kepler-1 b', 203, 10., 10., 12.0001), ('Other b', 204, 11., 11., 2.)])
        counts, _ = sl.build([('run-b', table(rows))], known, sl.folder() / 'signals.sqlite3', confirmed, located)
        db = sqlite3.connect(sl.folder() / 'signals.sqlite3')
        result = {tic: (status, json.loads(tags), json.loads(context)) for tic, status, tags, context in
                  db.execute('select tic, status, tags, context from signals')}
        db.close()
        self.assertIn('known-neighbor', result['200'][1], 'SPOC saw TOI 966.01 from a star 5 arcsec away')
        self.assertEqual(result['200'][2]['neighbor'], {'name': 'TOI 966.01', 'tic': '300', 'disposition': 'KP', 'confirmed': True, 'separation_arcsec': 5.2})
        self.assertIn('known-neighbor', result['201'][1], 'Twice the period is a simple alias')
        self.assertNotIn('known-neighbor', result['202'][1], 'Beyond 2.5 arcmin')
        self.assertEqual(result['203'][0], 'known', 'A confirmed planet on the same star is not a rejected signal')
        self.assertEqual((result['204'][0], result['204'][1]), ('rejected', ['toi-host']), 'A planet at another period is a reason to look')
        self.assertEqual((result['205'][1], result['205'][2]['neighbor']['confirmed']), (['toi-neighbor'], False),
                         'An unconfirmed or rejected TOI nearby is only a flag: either star may be the source')
        self.assertEqual((counts['planet_matched'], counts['located']), (1, 6))
        self.assertEqual(counts['tags']['known-neighbor'], 2)

    def test_community_candidates_and_simbad_binaries_are_flagged_by_name(self):
        rows = [row(600, 1, 9.11314), row(601, 1, 4.), row(602, 1, 5.)]
        ctoi = b'TIC ID|CTOI|Promoted to TOI|Period (days)|User Disposition\n600|600.01||9.112|PC\n601|601.01||7.3|PC\n'
        simbad = {'600': {'name': 'TYC 7243-1498-1', 'type': 'SB*'}, '602': {'name': 'HD 2', 'type': 'PM*'}}
        counts, _ = sl.build([('run-e', table(rows))], tois([]), sl.folder() / 'signals.sqlite3', ctoi_bytes=ctoi, simbad=simbad)
        db = sqlite3.connect(sl.folder() / 'signals.sqlite3')
        result = {tic: (json.loads(tags), json.loads(context)) for tic, tags, context in db.execute('select tic, tags, context from signals')}
        db.close()
        self.assertEqual(result['600'][0], ['binary-star', 'ctoi'], 'EBLM J1201-36: a known binary and an old CTOI')
        self.assertEqual((result['600'][1]['ctoi'], result['600'][1]['simbad']),
                         ({'name': 'TIC 600.01', 'disposition': 'PC'}, {'name': 'TYC 7243-1498-1', 'type': 'spectroscopic binary'}))
        self.assertEqual(result['601'][0], [], 'A CTOI at another period is a different signal')
        self.assertEqual(result['602'][0], [], 'Only binary object types count')
        self.assertEqual((counts['tags']['ctoi'], counts['tags']['binary-star']), (1, 1))

    def test_simbad_is_asked_in_batches_by_tic_name(self):
        asked = []
        def fetch(url, data=None, **kwargs):
            asked.append(data['query'].count("'TIC "))
            return b'id,main_id,otype\n"TIC 5","HD 5","EB*"\n'
        with patch.object(sl, 'request_bytes', side_effect=fetch):
            found = sl.simbad_types([str(n) for n in range(1, 851)])
        self.assertEqual(asked, [400, 400, 50])
        self.assertEqual(found, {'5': {'name': 'HD 5', 'type': 'EB*'}})

    def test_identical_uncertainties_across_a_run_are_placeholders(self):
        rows = [row(400 + i, 1, 3. + i / 100, tce_dicco_msky_err=1. + i / 100) for i in range(120)]
        counts, _ = sl.build([('run-c', table(rows))], tois([]), sl.folder() / 'signals.sqlite3')
        self.assertEqual(counts['placeholder_columns'], ['tce_duration_err', 'tce_period_err', 'tce_time0bt_err'])
        sl._write_state(counts=counts)
        item = next(i for i in sl.page(self.owner, hidden=True)['items'] if i['tic'] == '400')
        seed = sl.seed(*sl.get(self.owner, item['id']))
        self.assertEqual((seed['period_error_days'], seed['epoch_error_days'], seed['duration_error_hours']), (None, None, None))
        self.assertEqual(seed['provenance']['placeholder_uncertainties'], ['tce_duration_err', 'tce_period_err', 'tce_time0bt_err'])
        varied = [row(500 + i, 1, 3., tce_period_err=1e-5 * (i + 1)) for i in range(120)]
        counts, _ = sl.build([('run-d', table(varied))], tois([]), sl.folder() / 'signals.sqlite3')
        self.assertNotIn('tce_period_err', counts['placeholder_columns'])

    def test_positions_are_cached_and_only_new_stars_are_requested(self):
        asked = []
        def fetch(url, data=None, **kwargs):
            group = json.loads(data['request'])['params']['filters'][0]['values']
            asked.append(group)
            return json.dumps({'status': 'COMPLETE', 'data': [{'ID': int(t), 'ra': 1., 'dec': 2.} for t in group if t != '9']}).encode()
        with patch.object(sl, 'request_bytes', side_effect=fetch):
            self.assertEqual(sl.positions(['5', '9']), {'5': [1., 2.], '9': None})
            self.assertEqual(sl.positions(['5', '9', '6']), {'5': [1., 2.], '9': None, '6': [1., 2.]})
        self.assertEqual(asked, [['5', '9'], ['6']], 'A star missing from the TIC is not asked again')

    def test_load_records_sources_and_failures_keep_the_previous_index(self):
        def fetch(url, params=None, data=None, **kwargs):
            if url == sl.SIMBAD_URL:
                return b'id,main_id,otype\n"TIC 104","HD 104","SB*"\n'
            if url == sl.CTOI_URL:
                return b'TIC ID|CTOI|Promoted to TOI|Period (days)|User Disposition\n105|105.01||7.0|PC\n'
            if data:
                group = json.loads(data['request'])['params']['filters'][0]['values']
                return json.dumps({'status': 'COMPLETE', 'data': [{'ID': int(t), 'ra': 1., 'dec': 2.} for t in group]}).encode()
            if url.endswith('.csv'):
                return table(self.rows)
            return planets([]) if 'pscomppars' in params['query'] else self.tois
        with patch.object(sl, 'request_bytes', side_effect=fetch):
            done = sl.load()
        self.assertEqual(done['state'], 'ready')
        self.assertEqual(done['counts']['rejected'], 7)
        self.assertEqual((done['simbad']['found'], done['counts']['tags']['binary-star'], done['counts']['tags']['ctoi']), (1, 1, 1))
        self.assertTrue((sl.folder() / 'sources' / f'{done["ctoi_catalog"]["sha256"]}.csv').exists())
        def offline(url, params=None, data=None, **kwargs):
            if url in (sl.SIMBAD_URL, sl.CTOI_URL):
                raise ArchiveError('unavailable')
            return fetch(url, params, data, **kwargs)
        sl._write_state(attempted_at=0)
        with patch.object(sl, 'request_bytes', side_effect=offline):
            partial = sl.load()
        self.assertEqual(partial['state'], 'ready', 'Context sources are optional')
        self.assertEqual((partial['simbad']['error'], 'binary-star' in partial['counts']['tags']), ('unavailable', False))
        self.assertEqual(len(done['sources']), len(sl.TCE_RUNS))
        self.assertTrue((sl.folder() / 'sources' / f'{done["sources"][0]["sha256"]}.csv').exists())
        with patch.object(sl, 'request_bytes', side_effect=ArchiveError('MAST unavailable')):
            failed = sl.load()
        self.assertEqual(failed['state'], 'ready', 'The previous complete index stays usable')
        self.assertIn('MAST unavailable', failed['message'])
        self.assertEqual(len(self.items()), 6)

    def test_reloads_wait_after_the_last_attempt(self):
        started = []
        class Thread:
            alive = False
            def __init__(self, **kwargs): pass
            def start(self): started.append(self); self.alive = True
            def is_alive(self): return self.alive
        sl._write_state(state='ready', message='', attempted_at=time.time() - 120, triage_version=sl.TRIAGE_VERSION)
        with patch.object(sl, '_thread', None), patch.object(sl.threading, 'Thread', Thread):
            with self.assertRaisesRegex(ValueError, 'Reload available in 58 min'):
                sl.refresh()
            sl._write_state(triage_version='second-look-triage-0')
            self.assertEqual('Rules changed. Reload.', sl.status(self.owner)['message'])
            self.assertEqual(sl.refresh()['state'], 'loading', 'An index built by older rules can be rebuilt at once')
            started.pop().alive = False
            sl._write_state(state='ready', message='', triage_version=sl.TRIAGE_VERSION, attempted_at=time.time() - 120)
            sl._write_state(message='Could not load the published lists: MAST unavailable')
            self.assertEqual(sl.refresh()['state'], 'loading', 'A failed load can be retried after a minute')
            self.assertEqual(sl.refresh()['state'], 'loading', 'A load in progress is not started twice')
            self.assertEqual(len(started), 1)
            started[0].alive = False
            sl._write_state(state='failed')
            with self.assertRaisesRegex(ValueError, 'Reload available in 1 min[.]'):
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


class HostTests(Fixture):
    def test_detail_lists_the_known_tois_and_planets_on_the_star(self):
        archive = sl.folder() / 'sources'
        archive.mkdir(parents=True, exist_ok=True)
        import hashlib
        toi_digest = hashlib.sha256(self.tois).hexdigest()
        (archive / f'{toi_digest}.csv').write_bytes(self.tois)
        sl._write_state(toi_catalog={'sha256': toi_digest})
        self.assertEqual(sl.host_signals('102'), [{'name': 'TOI 902.01', 'period_days': 5.0, 'disposition': 'PC'}])
        self.assertEqual(sl.host_signals('999'), [])
        sl._write_state(toi_catalog={'sha256': 'f' * 64})
        self.assertEqual(sl.host_signals('102'), [], 'A missing snapshot shows nothing rather than failing')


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
