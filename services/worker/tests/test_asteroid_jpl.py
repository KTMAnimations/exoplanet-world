from pathlib import Path
import json,sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.asteroids import device, findings, identification, jpl, known
from test_asteroid_device import prepared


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
    lost=identification.resolve({**saved,'jpl_check':evidence(obs,480,524088.)})
    assert lost['catalog_status']=='unmatched' and 'lost orbit' in lost['known_object_check']['summary']
    # Still reachable, a known object nearby, or no answer: the track stays ambiguous.
    assert identification.resolve({**saved,'jpl_check':evidence(obs,480,600.)})['catalog_status']=='ambiguous'
    assert identification.resolve({**saved,'jpl_check':evidence(obs,480,2.4,near=[('Other',12.)])})['catalog_status']=='ambiguous'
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
    assert [d[2] for d in findings.pending_rechecks(m)]==[flag['id']]
    findings.apply_recheck(m,path,identity,flag['id'],measured['track_id'],evidence(obs,480,2.4))
    saved=findings.get(path,identity,flag['id'])['result']['track']
    assert saved['catalog_status']=='unmatched' and saved['jpl_check']['state']=='complete'
    assert m.get(owner,job)['result']['tracks'][0]['catalog_status']=='unmatched'
    with m.shared.transaction() as state:
        candidates=list(state['candidates'].values())
    assert len(candidates)==1 and candidates[0]['reviews'][owner]['decision']=='keep'
    assert findings.pending_rechecks(m)==[]
