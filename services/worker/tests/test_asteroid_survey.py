"""Search-queue lifecycle, scientific provenance gates and archive pairing."""
import copy
import json
from pathlib import Path
import sys
from uuid import uuid4
from unittest.mock import Mock
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.asteroids import fields, survey, pixels, orbits
from app.asteroids.archive import ArchiveError
from app.asteroids.api import Create
from app.asteroids.manager import AsteroidManager
from app.rubin.storage import atomic_json, read_json


def observation(i, *, night=0):
    return {'id': str(i), 'exposure': f'frame-{i}-{night}', 'mjd_utc': 60373.2+night+i/1440,
            'date_utc': f'2024-03-{4+night:02d}T04:00:00Z', 'ra': 150+i*.001, 'dec': 3., 'uncertainty_arcsec': .3}


def track(identity='a'*20, status='unmatched', night=0):
    return {'id': identity, 'catalog_status': status, 'observations': [observation(i, night=night) for i in range(4)]}


def manager(tmp_path):
    m = AsteroidManager(root=tmp_path); m.thread = Mock(); m.thread.is_alive.return_value = True
    owner = str(uuid4()); job = m.create(owner, survey=True)
    return m, owner, job['id'], m.directory(owner, job['id'])


def test_calibration_versions_are_paired_exactly_and_ties_rejected():
    def row(product, version, extension=1):
        return {'prodtype': product, 'access_url': f'https://datalab.noirlab.edu/svc/cutout?extn={extension}&siaRef=x_{"ooi" if product == "image" else "ood"}_r_{version}.fits.fz'}
    records = [row(k,v) for v in ['saneo','v1','v2'] for k in ['image','dqmask']]
    image, mask = fields.calibration_pair(records)
    assert '_v2.' in image['access_url'] and image['access_url'].replace('_ooi_','_ood_') == mask['access_url']
    assert fields.calibration_pair(records+[row(k,'v2',2) for k in ['image','dqmask']]) is None
    image, mask = fields.calibration_pair([r for r in records if r != row('dqmask','v2')])
    assert '_v1.' in image['access_url']
    assert fields.calibration_pair([row('image','v1'), row('dqmask','v2')]) is None


def test_exposure_planning_requires_real_cadence_and_prefers_opposition():
    rows = []
    for pointing,ra in enumerate([55.,150.]):
        for i in range(4):
            rows.append({'obs_id': f'ct4m20240304t0{pointing}{i}000', 'date_obs': f'2024-03-04T0{pointing}:{i*10:02d}:00',
                         'ra_j2000': ra, 'dec_j2000': 3., 'filter': 'r'})
    groups = survey.repeated_pointings(rows)
    assert groups[0]['ra'] == 150
    assert not survey.repeated_pointings(rows[:3])
    mixed = copy.deepcopy(rows[:4]); mixed[0]['filter'] = 'g'
    assert not survey.repeated_pointings(mixed)
    assert survey.separation(359.99,0,.01,0) == pytest.approx(.02)


def test_search_source_contract_is_exclusive():
    assert Create(survey=True).survey
    for values in [{'survey': False}, {'survey': True,'search':{'date':'2024-03-04','ra':150,'dec':3}}, {}, {'survey':True,'dataset':'a'}]:
        with pytest.raises(ValueError): Create(**values)


def test_planned_window_is_safe_and_clipped_to_utc_night(tmp_path, monkeypatch):
    search = {'date':'2024-03-04','ra':150,'dec':3,'start_utc':'2024-03-04T23:10:00'}
    queries = []
    def query(sql, directory):
        queries.append(sql); return [], {}
    monkeypatch.setattr(fields, 'query', query)
    with pytest.raises(ArchiveError): fields.metadata(search,tmp_path)
    assert "date_obs >= '2024-03-04T23:10:00'" in queries[0]
    assert "date_obs < '2024-03-05T00:00:00'" in queries[0]
    for stamp in ['2024-03-05T01:00:00','2024-03-04T00:00:00+01:00',"2024-03-04';select 1"]:
        with pytest.raises(ArchiveError): fields.validate({**search,'start_utc':stamp})


def test_archive_inventories_keep_independent_date_cursors(tmp_path, monkeypatch):
    queries = []
    def query(sql, directory):
        queries.append(sql); return [], {}
    monkeypatch.setattr(survey,'query',query)
    with pytest.raises(ArchiveError):
        survey.plan(tmp_path,before={'all':'2024-03-03T00:00:00','broad':'2020-10-21T00:00:00'})
    assert "date_obs < '2024-03-03T00:00:00'" in queries[0]
    assert "date_obs < '2020-10-21T00:00:00'" in queries[1]
    assert len(queries) == 2


def test_survey_refills_in_fair_resumable_slices(tmp_path, monkeypatch):
    m,owner,job,path = manager(tmp_path)
    inventory = {'fields':[{'date':'2024-03-04','ra':float(i),'dec':3.} for i in range(8)],
                 'sha256':'test','scope':'Metadata-only','sources':[]}
    monkeypatch.setattr(survey,'plan',lambda *a,**k: copy.deepcopy(inventory))
    monkeypatch.setattr(pixels,'run',lambda *a,**k: {'tracks':[],'detections':0})
    m._run(path); first = m.get(owner,job)
    assert first['state'] == 'queued' and first['survey']['cursor'] == 6
    m._run(path); second = m.get(owner,job)
    assert second['state'] == 'ready' and second['survey']['cursor'] == 8
    assert second['survey']['searched'] == 8


def test_survey_publishes_only_checked_images_and_resumes_exactly(tmp_path, monkeypatch):
    m, owner, job, path = manager(tmp_path)
    inventory = {'fields':[{'date':'2024-03-04','ra':float(i),'dec':3.} for i in range(4)],
                 'sha256':'test', 'scope':'Metadata-only', 'sources':[], 'inventory_cursor':'2024-03-03T00:00:00'}
    monkeypatch.setattr(survey, 'plan', lambda *a,**k: copy.deepcopy(inventory))
    def run(search, directory, *args):
        i = int(search['ra'])
        if i == 0: raise ArchiveError('No image coverage')
        candidate = track(chr(97+i)*20, 'catalog_match' if i == 1 else 'unmatched')
        target = directory/candidate['id']; target.mkdir(parents=True)
        atomic_json(target/'images.json', {'state':'ready','frames':[{'index':0}]})
        (target/'frame-0.png').write_bytes(b'\x89PNG\r\n\x1a\n')
        return {'tracks':[candidate], 'detections':4}
    monkeypatch.setattr(pixels, 'run', run)
    m._run(path)
    result = m.get(owner,job)
    assert result['state'] == 'ready'
    assert result['survey'] == {'cursor':4,'searched':3,'failed':1,'known':1,'unchecked':0,'duplicates':1,'total':4,'batch':1}
    assert len(result['result']['tracks']) == 1
    assert result['result']['tracks'][0]['images']['state'] == 'ready'
    assert len(m.export(owner,job)['field_results']) == 3
    assert m.create(owner,survey=True)['id'] == job
    # A crash between the result checkpoint and the job-status update cannot
    # re-count completed fields or duplicate the review queue.
    stale = read_json(path/'job.json'); stale['survey']['cursor'] = 0; atomic_json(path/'job.json',stale)
    next_plan = {**inventory,'fields':[{'date':'2024-03-05','ra':4.,'dec':3.}]}
    monkeypatch.setattr(survey,'plan',lambda *a,**k: copy.deepcopy(next_plan))
    m.action(owner,job,'continue'); m._run(path)
    result = m.get(owner,job)
    assert result['survey']['searched'] == 4 and result['survey']['cursor'] == 5
    assert len(result['result']['tracks']) == 1


def test_accepted_review_queues_followup_and_revision_cancels_it(tmp_path):
    m,owner,job,path = manager(tmp_path)
    atomic_json(path/'result.json', {'tracks':[track()]})
    m._update(path,state='ready')
    first = m.review(owner,job,'a'*20,'keep',observer_code='TEST',reviewer_id=owner)
    state = read_json(path/('a'*20)/'followup.json')
    assert state['state'] == 'queued' and len(state['fields']) == 8
    assert m.review(owner,job,'a'*20,'keep',observer_code='TEST',reviewer_id=owner) == first
    m.review(owner,job,'a'*20,'artifact',observer_code='TEST',reviewer_id=owner)
    assert read_json(path/('a'*20)/'followup.json')['state'] == 'cancelled'
    with pytest.raises(ArchiveError): m.followup_action(owner,job,'a'*20,'retry')


def test_rubin_tile_reviews_do_not_start_a_decam_followup(tmp_path):
    m,owner,job,path = manager(tmp_path)
    atomic_json(path/'job.json', {**read_json(path/'job.json'), 'survey': None, 'rubin': {'key':'k','schema':'dp1','date':'2024-11-20','ra':1.,'dec':2.,'span_minutes':30,'visits':[]}})
    atomic_json(path/'result.json', {'tracks':[track()]})
    m._update(path,state='ready')
    review = m.review(owner,job,'a'*20,'keep',observer_code='TEST',reviewer_id=owner)
    assert review['decision'] == 'keep' and not (path/('a'*20)/'followup.json').exists()


def test_followup_proposals_are_not_asserted_as_links(tmp_path, monkeypatch):
    m,owner,job,path = manager(tmp_path)
    atomic_json(path/'result.json', {'tracks':[track()]}); m._update(path,state='ready')
    m.review(owner,job,'a'*20,'keep',observer_code='TEST',reviewer_id=owner)
    state_path = path/('a'*20)/'followup.json'; state = read_json(state_path); state['fields'] = state['fields'][:2]; atomic_json(state_path,state)
    calls = []
    def run(search, directory, checkpoint):
        calls.append(search); return {'tracks':[track('b'*20), track('c'*20,'catalog_match'), track('d'*20,'unchecked')]}
    monkeypatch.setattr(pixels,'run',run)
    m._followup(state_path)
    state = read_json(state_path)
    assert state['state'] == 'ready' and len(state['groups']) == 2
    assert all(len(g['tracks']) == 1 for g in state['groups'])
    assert len(m.get(owner,job)['result']['tracks'][0]['observations']) == 4
    assert len(calls) == 2  # No server orbit fit; only the device tests hypotheses.


def test_local_cross_night_link_uses_withheld_night_and_rejects_ambiguity():
    fixture = json.loads((Path(__file__).parent/'fixtures/asteroid-orbits/ceres.json').read_text())['specification']
    base = {**fixture,'observations':fixture['observations'][:4]}
    base['followup_groups'] = [{'tracks':[{'id':f'night-{i}','catalog_status':'unmatched','observations':fixture['observations'][i:i+2]}]} for i in (4,6)]
    result = orbits.solve_with_followup(base)
    assert result['status'] == 'preliminary' and result['tested_associations'] == 1
    assert result['association_status'] == 'provisional'
    corrupt = copy.deepcopy(base)
    for o in corrupt['followup_groups'][-1]['tracks'][0]['observations']: o['ra'] += 30/3600
    assert orbits.solve_with_followup(corrupt)['elements'] is None
    ambiguous = copy.deepcopy(base); ambiguous['followup_groups'][0]['tracks'].append(copy.deepcopy(ambiguous['followup_groups'][0]['tracks'][0]))
    assert orbits.solve_with_followup(ambiguous)['status'] == 'ambiguous'
    crowded = copy.deepcopy(base); crowded['followup_groups'][0]['tracks'] *= 33
    assert orbits.solve_with_followup(crowded)['status'] == 'ambiguous'
    unchecked = copy.deepcopy(base); unchecked['followup_groups'][0]['tracks'][0]['catalog_status'] = 'unchecked'
    assert orbits.solve_with_followup(unchecked)['status'] == 'unavailable'
