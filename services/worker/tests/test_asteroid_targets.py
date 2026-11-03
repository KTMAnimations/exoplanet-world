from pathlib import Path
import json,sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pytest
from app.asteroids import findings, identification, known, targets
from app.asteroids.archive import ArchiveError
from test_asteroid_objects import MARKS, measured, observations
from test_asteroid_runs import ready

ROWS=[{'Num':'250837','Name':'2005 UW143','RA (hms)':'10 00 00.000','DEC (dms)':'+03 00 03.60','Err (arcsec)':'0.3','VMag (mag)':'20.8','dRA (arcsec/h)':'-30.0','dDEC (arcsec/h)':'12.0','Class':'MB>Middle'},
      {'Num':'','Name':'2024 AP1','RA (hms)':'10 00 02.000','DEC (dms)':'+02 59 50.00','Err (arcsec)':'170.7','VMag (mag)':'23.4','dRA (arcsec/h)':'25.7','dDEC (arcsec/h)':'-23.9','Class':'NEA>Amor'},
      {'Num':'','Name':'faint','RA (hms)':'10 00 00.000','DEC (dms)':'+03 00 00.00','Err (arcsec)':'10','VMag (mag)':'25.1','dRA (arcsec/h)':'0','dDEC (arcsec/h)':'0','Class':'MB'},
      {'Num':'','Name':'elsewhere','RA (hms)':'10 04 00.000','DEC (dms)':'+03 00 00.00','Err (arcsec)':'1','VMag (mag)':'19','dRA (arcsec/h)':'0','dDEC (arcsec/h)':'0','Class':'MB'}]


def test_predictions_come_from_the_cached_catalog_and_carry_motion_across_the_frames(tmp_path,monkeypatch):
    m,owner,job,path,packet,work=ready(tmp_path)
    calls=[]
    monkeypatch.setattr(known,'download',lambda *a,**k:(calls.append(1),json.dumps(ROWS).encode())[1])
    result=targets.predicted(path,packet)
    names=[i['name'] for i in result['items']]
    assert names==['2024 AP1','2005 UW143'] and len(calls)==1
    assert result['items'][0]['worth_measuring'] and not result['items'][1]['worth_measuring']
    uw=result['items'][1]; assert len(uw['marks'])==4 and all(0<=mark['x']<=1 for mark in uw['marks'])
    assert targets.predicted(path,packet)==result and len(calls)==1  # second call reads the cache
    with pytest.raises(ArchiveError):targets.raw_catalog(1,2,3,tmp_path/'nowhere') if monkeypatch.setattr(known,'cone',lambda *a:None) is None else None


def test_a_measured_prediction_is_identified_inside_its_own_uncertainty_but_not_beside_a_closer_object():
    obs=observations_like()
    far=[{'id':'2024 AP1','name':'2024 AP1','ra':o['ra']+40/3600,'dec':o['dec'],'uncertainty_arcsec':170.7} for o in obs]
    catalogs={o['exposure']:[row] for o,row in zip(obs,far)}
    assert identification.classify(obs,catalogs)['catalog_status']=='ambiguous'
    aimed=identification.classify(obs,catalogs,target='2024 AP1')
    assert aimed['catalog_status']=='catalog_match' and aimed['catalog_name']=='2024 AP1' and 'Provisional' in aimed['known_object_check']['summary']
    assert aimed['known_object_check']['identities'][0]['result']=='target'
    with_neighbour={o['exposure']:[row,{'id':'1','name':'One','ra':o['ra'],'dec':o['dec'],'uncertainty_arcsec':.1}] for o,row in zip(obs,far)}
    assert identification.classify(obs,with_neighbour,target='2024 AP1')['catalog_id']=='1'
    assert identification.classify(obs,catalogs,target='someone else')['catalog_status']=='ambiguous'


def observations_like():
    return [{'exposure':f'e{i}','ra':150+i*.0004,'dec':3.,'uncertainty_arcsec':.3} for i in range(4)]


def test_flags_remember_their_target_and_measurements_resolve_to_it(tmp_path,monkeypatch):
    m,owner,job,path,packet,work=ready(tmp_path)
    monkeypatch.setattr(findings.identification,'resolve',lambda track:track)
    seen={}
    def classify(obs,catalogs,target=None):
        seen['target']=target
        return {'catalog_status':'catalog_match','catalog_id':target,'catalog_name':target,'known_object_check':{'state':'complete','matches':[],'identities':[],'summary':'t'}}
    monkeypatch.setattr(findings.identification,'classify',classify)
    flag=findings.save(m,path,packet,MARKS,'keep','FIRST',owner,target='2024 AP1')
    assert flag['target']=='2024 AP1'
    done=findings.complete(m,path,packet,flag['id'],{'packet_sha256':work['sha256'],'method_sha256':flag['method_sha256'],'analysis_revision':0,
        'result':{'track':{'id':'c'*20,'observations':observations(work['rows'])},'images':{'manifest':{'frames':[{'index':i,'width':320} for i in range(4)]},'frames':__import__('test_asteroid_objects').track_frames()}}})
    assert seen['target']=='2024 AP1' and done['result']['track']['target']=='2024 AP1' and done['result']['track']['catalog_name']=='2024 AP1'


def test_a_broken_catalog_cache_is_a_clear_error_not_a_crash(tmp_path,monkeypatch):
    m,owner,job,path,packet,work=ready(tmp_path)
    monkeypatch.setattr(known,'download',lambda *a,**k:json.dumps(ROWS).encode())
    targets.predicted(path,packet)
    cached=next((path/'device'/packet/'known').glob('*.json'))
    cached.write_text('<html>busy</html>')
    monkeypatch.setattr(known,'cone',lambda *a:None)
    with pytest.raises(ArchiveError,match='no usable predictions'):targets.predicted(path,packet)
