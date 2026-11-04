from pathlib import Path
import json,sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.asteroids import device, findings, identification, jpl, known
from app.rubin.storage import atomic_json, read_json
from test_asteroid_device import prepared
from test_asteroid_shared import account


def observations(count=4):
    return [{'exposure':f'exp{i}','ra':205+i*.0005,'dec':-13.,'uncertainty_arcsec':.3,'mjd_utc':60000+i*.002} for i in range(count)]


def skybot(obs,offset,uncertainty,name='2020 QN45'):
    return {o['exposure']:[{'id':name,'name':name,'ra':o['ra']+offset/3600,'dec':o['dec'],'uncertainty_arcsec':uncertainty}] for o in obs}


def evidence(obs,offset,sigma,near=()):
    return {'state':'complete','identities':[{'identity':'2020 QN45','state':'complete','epochs':[
        {'exposure':o['exposure'],'ra':o['ra']+offset/3600,'dec':o['dec'],'sigma3_arcsec':sigma} for o in (obs[0],obs[-1])]}],
        'field':{'exposure':obs[0]['exposure'],'objects':[{'name':n,'separation_arcsec':s} for n,s in near]}}


def test_current_orbits_clear_identities_skybot_cannot_rule_out():
    obs=observations()
    saved={**known.classify(obs,skybot(obs,480,5569.65)),'observations':obs}
    assert identification.resolve(saved)['catalog_status']=='ambiguous'
    cleared=identification.resolve({**saved,'jpl_check':evidence(obs,480,2.4)})
    assert cleared['catalog_status']=='unmatched'
    assert "JPL's current orbits rule out 2020 QN45" in cleared['known_object_check']['summary']
    assert cleared['known_object_check']['identities'][0]['jpl']['result']=='ruled_out'
    lost=identification.resolve({**saved,'jpl_check':evidence(obs,480,524088.)})
    assert lost['catalog_status']=='unmatched' and 'lost orbit' in lost['known_object_check']['summary']
    # Still reachable, a known object nearby, or no answer: the track stays ambiguous.
    assert identification.resolve({**saved,'jpl_check':evidence(obs,480,600.)})['catalog_status']=='ambiguous'
    assert identification.resolve({**saved,'jpl_check':evidence(obs,480,2.4,near=[('Other',12.)])})['catalog_status']=='ambiguous'
    # A nearby object whose current orbit was tested and ruled out does not block.
    assert identification.resolve({**saved,'jpl_check':evidence(obs,480,2.4,near=[('(2020 QN45)',12.)])})['catalog_status']=='unmatched'
    assert identification.resolve({**saved,'jpl_check':{'state':'failed'}})['catalog_status']=='ambiguous'
    # A second close catalog object is never overridden by JPL evidence.
    close={**known.classify(obs,{o['exposure']:[*skybot([o],480,5569.65)[o['exposure']],{'id':'1','name':'One','ra':o['ra']+1.5/3600,'dec':o['dec'],'uncertainty_arcsec':5.}] for o in obs}),'observations':obs}
    assert identification.resolve({**close,'jpl_check':evidence(obs,480,2.4)})['catalog_status']=='ambiguous'


def test_horizons_positions_and_uncertainties_are_read_per_exposure(monkeypatch):
    obs=observations(2)
    table=("\n$$SOE\n 2020-Oct-21 00:05:42.890 Am  353.624920175  -3.471343400  2.362  2.144\n"
           " 2020-Oct-21 00:23:01.845  m  353.623983971  -3.471855847  2.333  2.154\n$$EOE\n")
    seen=[]
    monkeypatch.setattr(jpl,'download',lambda url,**kwargs:seen.append(kwargs['params']) or json.dumps({'result':table}).encode())
    result=jpl.horizons('2020 TE92',obs)
    assert result['state']=='complete' and seen[0]['COMMAND']=="'DES=2020 TE92;'"
    assert [(e['exposure'],e['ra'],e['sigma3_arcsec']) for e in result['epochs']]==[('exp0',353.624920175,2.362),('exp1',353.623983971,2.333)]
    assert jpl.horizons('599151',obs)['state']=='complete' and seen[1]['COMMAND']=="'599151;'"
    monkeypatch.setattr(jpl,'download',lambda url,**kwargs:json.dumps({'result':'No matches found.'}).encode())
    assert jpl.horizons('2020 TE92',obs)['state']=='unresolved'


def test_a_cleared_flag_becomes_a_shared_candidate_once(tmp_path,monkeypatch):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    work=device.packet(path,identity);track=submission['result']['tracks'][0];obs=track['observations']
    real=identification.classify
    monkeypatch.setattr(findings.identification,'classify',lambda o,c,*rest:real(o,skybot(o,480,5569.65)))
    flag=findings.save(m,path,identity,[{'index':0,'x':.4,'y':.5},{'index':3,'x':.6,'y':.5}],'keep','FIRST',owner)
    measured=findings.complete(m,path,identity,flag['id'],{'packet_sha256':work['sha256'],'method_sha256':flag['method_sha256'],
                               'analysis_revision':0,'result':{'track':track,'images':submission['images']['c'*20]}})
    assert measured['result']['track']['catalog_status']=='ambiguous'
    with m.shared.transaction() as state:assert not state['candidates']
    due=findings.pending_rechecks(m)
    assert [(d['flag'],d['observer']) for d in due]==[(flag['id'],'W84')]
    findings.apply_recheck(m,due[0],evidence(obs,480,2.4))
    saved=findings.get(path,identity,flag['id'])['result']['track']
    assert saved['catalog_status']=='unmatched' and saved['jpl_check']['state']=='complete'
    assert m.get(owner,job)['result']['tracks'][0]['catalog_status']=='unmatched'
    with m.shared.transaction() as state:
        candidates=list(state['candidates'].values())
    assert len(candidates)==1 and candidates[0]['reviews'][owner]['decision']=='keep'
    assert findings.pending_rechecks(m)==[]


def test_current_orbit_on_the_track_confirms_the_known_asteroid():
    obs=observations()
    saved={**known.classify(obs,skybot(obs,1.2,5569.65,'2024 WE105')),'observations':obs}
    on_track={'state':'complete','identities':[{'identity':'2024 WE105','state':'complete','epochs':[
        {'exposure':o['exposure'],'ra':o['ra']+.3/3600,'dec':o['dec'],'sigma3_arcsec':.8} for o in (obs[0],obs[-1])]}],
        'field':{'exposure':obs[0]['exposure'],'objects':[{'name':'2024 WE105','separation_arcsec':.3}]}}
    matched=identification.resolve({**saved,'jpl_check':on_track})
    assert matched['catalog_status']=='catalog_match' and matched['catalog_id']=='2024 WE105'
    assert "on JPL's current orbit" in matched['known_object_check']['summary']
    # Another known object JPL places near the track keeps it ambiguous.
    crowded={**on_track,'field':{**on_track['field'],'objects':[*on_track['field']['objects'],{'name':'2024 WG106','separation_arcsec':9.}]}}
    assert identification.resolve({**saved,'jpl_check':crowded})['catalog_status']=='ambiguous'


def test_rubin_tile_tracks_are_rechecked_from_x05_and_the_count_updates(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    obs=submission['result']['tracks'][0]['observations']
    tile=path.parent/'rubin-tile';tile.mkdir()
    atomic_json(tile/'job.json',{**read_json(path/'job.json'),'id':'rubin-tile','rubin':{'key':'k','schema':'dp1'},'message':'0 unlinked tracks to confirm · 9 detections linked from 4 visits'})
    track={'id':'d'*20,'observations':obs,**known.classify(obs,skybot(obs,480,5569.65))}
    atomic_json(tile/'result.json',{'tracks':[track]})
    due=findings.pending_rechecks(m)
    assert [(d['flag'],d['observer']) for d in due]==[(None,'X05')]
    findings.apply_recheck(m,due[0],evidence(obs,480,2.4))
    assert read_json(tile/'result.json')['tracks'][0]['catalog_status']=='unmatched'
    assert read_json(tile/'job.json')['message'].startswith('1 unlinked track to confirm ·')
    assert findings.pending_rechecks(m)==[]


def test_opening_search_offers_a_waiting_candidate_to_another_account(tmp_path,monkeypatch):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    work=device.packet(path,identity);track=submission['result']['tracks'][0]
    flag=findings.save(m,path,identity,[{'index':0,'x':.4,'y':.5},{'index':3,'x':.6,'y':.5}],'keep','FIRST',owner)
    findings.complete(m,path,identity,flag['id'],{'packet_sha256':work['sha256'],'method_sha256':flag['method_sha256'],
                      'analysis_revision':0,'result':{'track':track,'images':submission['images']['c'*20]}})
    other,other_job,other_path=account(m)
    assert not (m.get(other,other_job).get('result') or {}).get('tracks')
    m.offer_reviews(other,other_job)
    offered=m.get(other,other_job)['result']['tracks']
    assert len(offered)==1 and offered[0]['catalog_status']=='unmatched' and not offered[0].get('review')
    m.offer_reviews(owner,job)
    mine=m.get(owner,job)['result']['tracks']
    assert len(mine)==1 and mine[0]['review']['decision']=='keep'


def test_saved_evidence_is_redecided_without_new_lookups(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    obs=submission['result']['tracks'][0]['observations']
    tile=path.parent/'rubin-tile';tile.mkdir()
    atomic_json(tile/'job.json',{**read_json(path/'job.json'),'id':'rubin-tile','rubin':{'key':'k','schema':'dp1'},'message':'0 unlinked tracks to confirm · 9 detections linked from 4 visits'})
    saved=evidence(obs,480,2.4,near=[('(2020 QN45)',12.)])
    track={'id':'d'*20,'observations':obs,**known.classify(obs,skybot(obs,480,5569.65)),'jpl_check':saved}
    atomic_json(tile/'result.json',{'tracks':[track]})
    due=findings.pending_rechecks(m)
    assert len(due)==1 and due[0]['evidence']==saved
    findings.apply_recheck(m,due[0],due[0]['evidence'])
    assert read_json(tile/'result.json')['tracks'][0]['catalog_status']=='unmatched'
    assert findings.pending_rechecks(m)==[]


def test_stale_labels_are_redecided_and_rubin_tiles_count_waiting_tracks(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    obs=submission['result']['tracks'][0]['observations']
    tile=path.parent/'rubin-tile';tile.mkdir()
    atomic_json(tile/'job.json',{**read_json(path/'job.json'),'id':'rubin-tile','rubin':{'key':'k','schema':'dp1'},'message':'1 unlinked tracks to confirm · 9 detections linked from 4 visits'})
    known_track={'id':'k'*20,'observations':obs,**known.classify(obs,{o['exposure']:[{'id':'1','name':'One','ra':o['ra'],'dec':o['dec'],'uncertainty_arcsec':.1}] for o in obs}),'catalog_status':'ambiguous'}
    fresh={'id':'u'*20,'observations':obs,'catalog_status':'unmatched','known_object_check':{'state':'complete','matches':[]}}
    atomic_json(tile/'result.json',{'tracks':[known_track,fresh]})
    assert {j['id']:j.get('waiting') for j in m.jobs(owner)}['rubin-tile']==1
    due=findings.pending_rechecks(m)
    assert [(d['track']['id'],d['evidence']) for d in due]==[('k'*20,{})]
    findings.apply_recheck(m,due[0],due[0]['evidence'])
    saved=read_json(tile/'result.json')['tracks'][0]
    assert saved['catalog_status']=='catalog_match' and 'jpl_check' not in saved
    assert findings.pending_rechecks(m)==[]


def test_an_object_jpl_lists_on_the_track_but_skybot_omitted_is_tested_and_identified():
    obs=observations()
    saved={**known.classify(obs,skybot(obs,880,149865.,name='2020 RB155')),'observations':obs}
    ruled={'identity':'2020 RB155','state':'complete','epochs':[{'exposure':o['exposure'],'ra':o['ra']+880/3600,'dec':o['dec'],'sigma3_arcsec':2.1} for o in (obs[0],obs[-1])]}
    listed={'identity':'2020 RT111','name':'2020 RT111','source':'field','state':'complete',
            'epochs':[{'exposure':o['exposure'],'ra':o['ra']+.3/3600,'dec':o['dec'],'sigma3_arcsec':.5} for o in (obs[0],obs[-1])]}
    field={'exposure':obs[0]['exposure'],'objects':[{'name':'(2020 RT111)','separation_arcsec':.43}]}
    # Without testing the listed orbit, the nearby object keeps the track ambiguous.
    assert identification.resolve({**saved,'jpl_check':{'state':'complete','identities':[ruled],'field':field}})['catalog_status']=='ambiguous'
    matched=identification.resolve({**saved,'jpl_check':{'state':'complete','identities':[ruled,listed],'field':field}})
    assert matched['catalog_status']=='catalog_match' and matched['catalog_id']=='2020 RT111'
    assert 'SkyBoT did not list it' in matched['known_object_check']['summary']
    # A listed orbit that is far from the track clears it like any other.
    away={**listed,'epochs':[{**e,'ra':e['ra']+60/3600} for e in listed['epochs']]}
    assert identification.resolve({**saved,'jpl_check':{'state':'complete','identities':[ruled,away],'field':field}})['catalog_status']=='unmatched'
    # An untestable listed orbit stays possible.
    assert identification.resolve({**saved,'jpl_check':{'state':'complete','identities':[ruled,{**listed,'state':'unresolved'}],'field':field}})['catalog_status']=='ambiguous'


def test_sb_identification_names_parse_to_horizons_identities():
    assert jpl.designation('(2020 RT111)')==('2020 RT111',)
    assert jpl.designation('12345 Eros (A898 PA)')==('12345','A898 PA')
    assert jpl.designation('812934 (2006 BJ199)')==('812934','2006 BJ199')
    assert jpl.designation('C/2020 F3')==('C/2020 F3',)


def test_check_also_queries_listed_objects_skybot_omitted(monkeypatch):
    obs=observations()
    saved={**known.classify(obs,skybot(obs,880,149865.,name='2020 RB155')),'observations':obs}
    asked=[]
    monkeypatch.setattr(jpl,'horizons',lambda identity,ends,observer:asked.append(identity) or {'identity':identity,'state':'complete','epochs':[]})
    monkeypatch.setattr(jpl,'field',lambda o,observer:{'exposure':o['exposure'],'objects':[{'name':'(2020 RT111)','separation_arcsec':.4},
        {'name':'(2020 RB155)','separation_arcsec':20.},{'name':'(1999 XX1)','separation_arcsec':300.}]})
    evidence=jpl.check(saved)
    assert asked==['2020 RB155','2020 RT111'] and evidence['identities'][1]['source']=='field'
