"""Unattended contributors reuse the shared lease, source, catalog and commit checks."""
import base64
import copy
import io
from pathlib import Path
import sys
import time
from unittest.mock import Mock
from uuid import uuid4

import pytest
from astropy.time import Time
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.asteroids import autonomous, device, fields, known, survey
from app.asteroids.archive import ArchiveError
from app.asteroids.manager import AsteroidManager
from app.asteroids.shared import field_key
from app.rubin.storage import atomic_json, read_json

BROWSER = 'browser-' + 'a' * 16


class Immediate:
    def submit(self, fn, *args):
        fn(*args)


def manager(tmp_path, monkeypatch, fields_count=4):
    m = AsteroidManager(root=tmp_path); m.thread = Mock(); m.thread.is_alive.return_value = True
    m.autonomous.pool = Immediate()
    with m.shared.transaction() as state:
        state['imported'] = True
        state['inventory'] = {'inventory_cursor': {'all': '2024-01-01T00:00:00'}}
        for i in range(fields_count): m.shared._field(state, {'date': '2024-03-04', 'ra': 150. + i, 'dec': 3.})
    monkeypatch.setattr(survey, 'plan', lambda *a, **k: {'fields': [], 'sources': [], 'inventory_cursor': {'all': '2024-01-01T00:00:00'}})
    rows = [{'obs_id': f'exp{i}', 'date_obs': f'2024-03-04T00:{i*10:02d}:00', 'exptime': 60.,
             'access_url': f'image{i}', 'mask_url': f'mask{i}'} for i in range(4)]
    monkeypatch.setattr(fields, 'metadata', lambda search, directory: (copy.deepcopy(rows), {'selected_exposures': 4}))

    def fetch(url, search, directory):
        directory.mkdir(parents=True, exist_ok=True); p = directory / (url + '.fits.gz'); p.write_bytes(b'public fixture ' + url.encode())
        return p, {'sha256': 'original-' + url, 'url': url}
    monkeypatch.setattr(fields, 'fetch', fetch)
    monkeypatch.setattr(known, 'cone', lambda ra, dec, mjd, directory: ([], {'sha256': 'catalog', 'mjd': mjd}))
    return m


def account(m, measurer=True):
    owner = str(uuid4())
    if measurer:
        atomic_json(m.directory(owner) / 'measurer.json', {'name': 'A. B. Smith', 'observer_code': 'TEST', 'consent_at': 'now'})
    return owner


def ready(m, owner, key=BROWSER):
    first = m.autonomous.claim(owner, key, 'browser')
    if first['state'] == 'ready': return first['packet']
    assert first['state'] == 'preparing', first
    second = m.autonomous.claim(owner, key, 'browser')
    assert second['state'] == 'ready', second
    return second['packet']


def download(m, owner, key, work):
    path = m.autonomous.directory(owner, key, work['id'])
    for slot in range(len(work['files'])): device.source(m, path, work['id'], slot)
    for row in range(len(work['rows'])): device.catalog(path, work['id'], row)
    return path


def submission(work, *, status='unmatched', tracks=1):
    image = io.BytesIO(); Image.new('L', (320, 320)).save(image, format='PNG')
    frame = base64.b64encode(image.getvalue()).decode()
    output, images = [], {}
    for n in range(tracks):
        obs = [{'id': f'{n}-{i}', 'exposure': r['obs_id'], 'mjd_utc': float(Time(r['date_obs'], scale='utc').mjd) + 30 / 86400,
                'ra': work['search']['ra'] + i * .001 + n * .01, 'dec': work['search']['dec'], 'uncertainty_arcsec': .3,
                'date_utc': r['date_obs'], 'exptime': 60.} for i, r in enumerate(work['rows'])]
        track = {'id': f'{n:x}'.rjust(20, 'c'), 'catalog_status': status, 'observations': obs}
        output.append(track)
        images[track['id']] = {'manifest': {'frames': [{'index': i, 'width': 320} for i in range(4)]}, 'frames': [frame] * 4}
    return {'packet_sha256': work['sha256'], 'images': images,
            'result': {'tracks': output, 'implementation_sha256': device.source_hashes(), 'detections': 4 * tracks, 'source': {},
                       'coordinate_frame': 'ICRS', 'time_scale': 'UTC', 'observatory': {'mpc_code': 'W84'}}}


def test_claim_leases_a_field_without_review_assignments_or_a_visible_workspace(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch); owner = account(m)
    work = ready(m, owner)
    assert work['target']['kind'] == 'survey' and work['lazy_sources'] and work['shared_claim']
    state = read_json(m.shared.root / 'registry.json')
    leased = [f for f in state['fields'].values() if f.get('lease')]
    assert len(leased) == 1 and leased[0]['search'] == work['search']
    assert m.jobs(owner) == []  # Internal workspace stays out of Search and history.
    # The same contributor gets its existing field back; another gets a different one.
    assert ready(m, owner)['id'] == work['id']
    other = ready(m, owner, 'browser-' + 'b' * 16)
    assert other['search'] != work['search']


def test_unmatched_result_enters_shared_review_with_both_slots_open(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch); owner = account(m)
    work = ready(m, owner); download(m, owner, BROWSER, work)
    outcome = m.autonomous.result(owner, BROWSER, work['id'], submission(work), {'seconds': 41.5})
    assert outcome['tracks']['unmatched'] == 1 and outcome['inputs_released_bytes'] == 0
    state = read_json(m.shared.root / 'registry.json')
    entry = state['fields'][field_key(work['search'])]
    assert entry['complete'] and entry['automatic'] and not entry.get('lease')
    candidate, = state['candidates'].values()
    assert candidate['assignments'] == {} and candidate['reviews'] == {}
    # Retained public sources exist for a reviewable track.
    retained = read_json(m.shared.root / 'fields' / field_key(work['search']) / 'result.json')
    assert all(f['stored_path'] for f in retained['source_files'])
    # The owner's own human workspace receives it as an ordinary first review.
    human = m.create(owner, survey=True, execution='browser')
    m.shared.refill_reviews(m.directory(owner, human['id']))
    record = m.get(owner, human['id'])
    assert [t['shared_id'] for t in record['result']['tracks']] == [candidate['id']]
    m.review(owner, human['id'], candidate['id'], 'keep', observer_code='TEST', reviewer_id=owner)
    assert read_json(m.shared.root / 'registry.json')['candidates'][candidate['id']]['reviews'][owner]['decision'] == 'keep'
    # Continuous: the next claim advances without any click.
    following = ready(m, owner)
    assert following['id'] != work['id'] and following['search'] != work['search']
    summary = m.autonomous.summary(owner)
    assert summary['totals']['fields'] == 1 and summary['totals']['unmatched'] == 1
    assert summary['contributors'][0]['median_seconds'] == 41.5 and summary['contributors'][0]['state'] == 'field'


def test_field_with_only_known_objects_keeps_receipts_and_releases_input_bytes(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch); owner = account(m)
    work = ready(m, owner); path = download(m, owner, BROWSER, work)
    # The device's label is not trusted; the server's empty catalog makes it unmatched.
    monkeypatch.setattr(device.identification, 'classify', lambda obs, catalogs: {'catalog_status': 'catalog_match', 'catalog_id': '433', 'catalog_name': 'Eros'})
    outcome = m.autonomous.result(owner, BROWSER, work['id'], submission(work, status='catalog_match'))
    assert outcome['tracks']['catalog_match'] == 1 and outcome['inputs_released_bytes'] > 0
    assert not list((path / 'fields').rglob('*.fits.gz'))
    retained = read_json(m.shared.root / 'fields' / field_key(work['search']) / 'result.json')
    assert retained['source_files'] and all(f['stored_path'] is None and f['retained'] is False and f['receipt'] for f in retained['source_files'])
    assert m.shared.cached_source(work['search'], work['files'][0]['archive_url']) is None
    assert read_json(m.shared.root / 'registry.json')['candidates'] == {}


def test_reproduced_pixel_gate_failure_retires_field_but_transient_failure_does_not(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch, fields_count=6); owner = account(m)
    first = ready(m, owner); download(m, owner, BROWSER, first)
    assert m.autonomous.failure(owner, BROWSER, first['id'], first['sha256'], 'Static-star registration failed', 'field', {'failed_exposures': []})['recorded']
    key = field_key(first['search'])
    entry = read_json(m.shared.root / 'registry.json')['fields'][key]
    assert not entry.get('unusable') and entry['retry_after'] > time.time() + 23 * 3600
    # A second, independent contributor reproduces it after the retry delay.
    with m.shared.transaction() as state: state['fields'][key]['retry_after'] = 0
    with m.shared.transaction() as state:
        for other, value in state['fields'].items():
            if other != key: value['retry_after'] = time.time() + 999
    native = f'device-{uuid4()}-0'
    second = ready(m, owner, native)
    assert second['search'] == first['search']
    m.autonomous.failure(owner, native, second['id'], second['sha256'], 'Static-star registration failed', 'field', None)
    assert read_json(m.shared.root / 'registry.json')['fields'][key]['unusable']
    # Transient failure: one-hour retry, never retired; not a negative result.
    with m.shared.transaction() as state:
        for value in state['fields'].values(): value['retry_after'] = 0
    third = ready(m, owner, native)
    m.autonomous.failure(owner, native, third['id'], third['sha256'], 'Image download failed (503)', 'transient', None)
    entry = read_json(m.shared.root / 'registry.json')['fields'][field_key(third['search'])]
    assert not entry.get('unusable') and not entry.get('complete') and entry['retry_after'] < time.time() + 3700
    totals = m.autonomous.summary(owner)['totals']
    assert totals['failed'] == 3 and totals['fields'] == 0


def test_stale_and_foreign_submissions_are_fenced(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch); owner = account(m)
    work = ready(m, owner); download(m, owner, BROWSER, work)
    with m.shared.transaction() as state: state['fields'][field_key(work['search'])]['lease']['expires'] = 0
    with pytest.raises(ArchiveError, match='reservation expired'): m.autonomous.heartbeat(owner, BROWSER)
    with pytest.raises(ArchiveError): m.autonomous.result(owner, BROWSER, work['id'], submission(work))
    # Another account cannot address this contributor's packet.
    with pytest.raises(ArchiveError): m.autonomous.result(account(m), BROWSER, work['id'], submission(work))
    # The expired field is reassigned rather than lost.
    replacement = ready(m, owner)
    assert replacement['id'] != work['id']


def test_release_returns_the_field_without_penalty(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch); owner = account(m)
    work = ready(m, owner)
    assert m.autonomous.release(owner, BROWSER)['released']
    entry = read_json(m.shared.root / 'registry.json')['fields'][field_key(work['search'])]
    assert not entry.get('lease') and entry.get('retry_after', 0) == 0 and entry['attempts'] == 1


def test_measurer_version_and_storage_gates(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch)
    with pytest.raises(ArchiveError, match='Set your name'): m.autonomous.claim(account(m, measurer=False), BROWSER, 'browser')
    owner = account(m)
    with pytest.raises(autonomous.Outdated): m.autonomous.claim(owner, f'device-{uuid4()}-1', 'native', {'pixels.py': 'old'})
    monkeypatch.setattr(autonomous, 'budget_bytes', lambda: 0)
    assert m.autonomous.claim(owner, BROWSER, 'browser')['state'] == 'waiting'
    with pytest.raises(ArchiveError): m.autonomous.claim(owner, 'browser-short', 'browser')


def test_no_available_fields_waits_instead_of_spinning(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch, fields_count=0); owner = account(m)
    assert m.autonomous.claim(owner, BROWSER, 'browser')['state'] == 'preparing'
    waiting = m.autonomous.claim(owner, BROWSER, 'browser')
    assert waiting['state'] == 'waiting' and waiting['retry_after'] >= 200


def test_archive_metadata_failure_records_the_field_and_moves_on(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch); owner = account(m)
    monkeypatch.setattr(fields, 'metadata', Mock(side_effect=ArchiveError('Fewer than four public DECam exposures cover this night and pointing')))
    assert m.autonomous.claim(owner, BROWSER, 'browser')['state'] == 'preparing'
    summary = m.autonomous.summary(owner)
    assert summary['totals']['failed'] == 1 and summary['recent'][0]['reason'].startswith('Fewer than four')
    state = read_json(m.shared.root / 'registry.json')
    assert sum(1 for f in state['fields'].values() if f.get('retry_after', 0) > time.time() + 3600) == 1


def test_workspace_rotates_before_the_per_search_limit(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch); owner = account(m)
    work = ready(m, owner); download(m, owner, BROWSER, work)
    m.autonomous.result(owner, BROWSER, work['id'], submission(work))
    monkeypatch.setattr(autonomous, 'WORKSPACE_BYTES', 1)
    following = ready(m, owner)
    index = read_json(m.directory(owner) / 'autonomous.json')['contributors'][BROWSER]
    assert index['generation'] == 1 and len(index['jobs']) == 2
    assert m.autonomous.directory(owner, BROWSER, following['id']).name == index['jobs'][-1]
    assert m.autonomous.directory(owner, BROWSER, work['id']).name == index['jobs'][0]
    assert m.autonomous.summary(owner)['totals']['fields'] == 1


def test_api_routes_map_outdated_helpers_to_409(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.asteroids.api import router
    m = manager(tmp_path, monkeypatch); owner = account(m)
    app = FastAPI(); app.include_router(router(m, lambda: None)); client = TestClient(app)
    response = client.post(f'/asteroids/{owner}/auto/device-{uuid4()}-0/claim', json={'runtime': 'native', 'implementation_sha256': {'pixels.py': 'x'}})
    assert response.status_code == 409 and 'updated helper' in response.json()['detail']
    assert client.post(f'/asteroids/{owner}/auto/nope/claim', json={'runtime': 'browser'}).status_code == 404
    claimed = client.post(f'/asteroids/{owner}/auto/{BROWSER}/claim', json={'runtime': 'browser'}).json()
    assert claimed['state'] in {'preparing', 'ready'}
    work = client.post(f'/asteroids/{owner}/auto/{BROWSER}/claim', json={'runtime': 'browser'}).json()['packet']
    base = f'/asteroids/{owner}/auto/{BROWSER}/fields/{work["id"]}'
    receipt = client.get(base + '/sources/0').json()
    assert receipt['stored_sha256'] and client.get(base + '/files/0').content.startswith(b'public fixture')
    assert client.get(base + '/known/0').json()['objects'] == []
    for row in range(1, len(work['files'])): client.get(base + f'/sources/{row}')
    for row in range(1, len(work['rows'])): client.get(base + f'/known/{row}')
    saved = client.post(base + '/result', json={**submission(work), 'timing': {'seconds': 12.5}})
    assert saved.status_code == 200, saved.text
    assert client.get(f'/asteroids/{owner}/auto').json()['totals']['unmatched'] == 1


def test_unexpected_preparation_fault_never_charges_the_field(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch); owner = account(m)
    monkeypatch.setattr(fields, 'metadata', Mock(side_effect=KeyError('attempts')))
    assert m.autonomous.claim(owner, BROWSER, 'browser')['state'] == 'preparing'
    state = read_json(m.shared.root / 'registry.json')
    assert not any(f.get('field_failures') or f.get('lease') for f in state['fields'].values())
    assert m.autonomous.summary(owner)['totals']['failed'] == 0
    assert m.autonomous.claim(owner, BROWSER, 'browser')['state'] == 'waiting'


def test_jpl_recheck_shares_an_automatic_track_skybot_left_ambiguous(tmp_path, monkeypatch):
    from app.asteroids import findings
    m = manager(tmp_path, monkeypatch); owner = account(m)
    work = ready(m, owner)
    # One poorly known orbit whose SkyBoT uncertainty covers the whole field.
    monkeypatch.setattr(known, 'cone', lambda ra, dec, mjd, directory: (
        [{'id': '2020 QN45', 'name': '2020 QN45', 'ra': ra, 'dec': dec, 'uncertainty_arcsec': 5569.65}], {'sha256': 'catalog', 'mjd': mjd}))
    path = download(m, owner, BROWSER, work)
    outcome = m.autonomous.result(owner, BROWSER, work['id'], submission(work), {})
    assert outcome['tracks']['ambiguous'] == 1 and outcome['inputs_released_bytes'] == 0
    assert read_json(m.shared.root / 'registry.json')['candidates'] == {}
    item, = findings.pending_rechecks(m)
    assert item['field'] == work['target']['index'] and item['evidence'] is None
    obs = item['track']['observations']
    cleared = {'state': 'complete', 'identities': [{'identity': '2020 QN45', 'state': 'complete', 'epochs': [
        {'exposure': o['exposure'], 'ra': o['ra'] + 480 / 3600, 'dec': o['dec'], 'sigma3_arcsec': 2.4} for o in (obs[0], obs[-1])]}],
        'field': {'exposure': obs[0]['exposure'], 'objects': []}}
    findings.apply_recheck(m, item, cleared)
    candidate, = read_json(m.shared.root / 'registry.json')['candidates'].values()
    assert candidate['assignments'] == {} and candidate['track']['catalog_status'] == 'unmatched'
    saved = read_json(path / 'fields' / f"{work['target']['index']:04d}" / 'result.json')
    assert saved['tracks'][0]['shared_id'] == candidate['id']
    retained = read_json(m.shared.root / 'fields' / field_key(work['search']) / 'result.json')
    assert retained['tracks'][0]['catalog_status'] == 'unmatched' and all(f['stored_path'] for f in retained['source_files'])
    assert m.autonomous.summary(owner)['totals']['unmatched'] == 1 and m.autonomous.summary(owner)['totals']['ambiguous'] == 0
    assert findings.pending_rechecks(m) == []


def test_jpl_recheck_identifying_an_automatic_track_releases_its_inputs(tmp_path, monkeypatch):
    from app.asteroids import findings
    m = manager(tmp_path, monkeypatch); owner = account(m)
    work = ready(m, owner)
    monkeypatch.setattr(known, 'cone', lambda ra, dec, mjd, directory: (
        [{'id': '2020 QN45', 'name': '2020 QN45', 'ra': ra, 'dec': dec, 'uncertainty_arcsec': 5569.65}], {'sha256': 'catalog', 'mjd': mjd}))
    path = download(m, owner, BROWSER, work)
    m.autonomous.result(owner, BROWSER, work['id'], submission(work), {})
    item, = findings.pending_rechecks(m)
    obs = item['track']['observations']
    on_track = {'state': 'complete', 'identities': [{'identity': '2020 QN45', 'state': 'complete', 'epochs': [
        {'exposure': o['exposure'], 'ra': o['ra'], 'dec': o['dec'], 'sigma3_arcsec': 1.} for o in (obs[0], obs[-1])]}],
        'field': {'exposure': obs[0]['exposure'], 'objects': [{'name': '2020 QN45', 'separation_arcsec': .2}]}}
    findings.apply_recheck(m, item, on_track)
    assert read_json(m.shared.root / 'registry.json')['candidates'] == {}
    folder = path / 'fields' / f"{work['target']['index']:04d}"
    assert read_json(folder / 'result.json')['tracks'][0]['catalog_id'] == '2020 QN45'
    assert not list((folder / 'fields').glob('*.fits.gz')) and read_json(folder / 'inputs-released.json')['bytes'] > 0
    retained = read_json(m.shared.root / 'fields' / field_key(work['search']) / 'result.json')
    assert all(f['stored_path'] is None for f in retained['source_files'])
    assert not list((m.shared.root / 'fields' / field_key(work['search']) / 'sources').glob('*'))
    totals = m.autonomous.summary(owner)['totals']
    assert totals['catalog_match'] == 1 and totals['ambiguous'] == 0
