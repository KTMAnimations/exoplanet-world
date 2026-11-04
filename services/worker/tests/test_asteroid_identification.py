from app.asteroids import identification, known


def observations(count=8):
    return [{'exposure':f'exp{i}','ra':205+i*.0005,'dec':-13.,'uncertainty_arcsec':.3} for i in range(count)]


def row(identity,name,obs,offset=0.,uncertainty=.14,**extra):
    return {'id':identity,'name':name,'ra':obs['ra']+offset/3600/.9744,'dec':obs['dec'],'uncertainty_arcsec':uncertainty,**extra}


def catalogs(obs,*objects):
    return {o['exposure']:[row(*spec[:2],o,*spec[2:]) for spec in objects] for o in obs}


def test_lost_orbits_do_not_block_a_precise_prediction_at_every_exposure():
    obs=observations()
    result=identification.classify(obs,catalogs(obs,('250837','2005 UW143',.1,.48),('2020 QN45','2020 QN45',480,5569.65),('2020 RE116','2020 RE116',807,7508.55)))
    assert result['catalog_status']=='catalog_match' and result['catalog_id']=='250837'
    assert result['catalog_name']=='(250837) 2005 UW143'
    assert 'Matches (250837) 2005 UW143 at 8 of 8 exposures' in result['known_object_check']['summary']
    assert [i['result'] for i in result['known_object_check']['identities']]==['match','uncertain','uncertain']


def test_second_close_object_stays_ambiguous():
    obs=observations()
    result=identification.classify(obs,catalogs(obs,('1','One',.1),('2','Two',.2)))
    assert result['catalog_status']=='ambiguous' and result['catalog_id'] is None
    assert 'One, Two' in result['known_object_check']['summary']


def test_exact_times_reject_a_prediction_with_different_motion():
    obs=observations(4)
    cats={o['exposure']:[row('1','One',o,offset)] for o,offset in zip(obs,(-1.8,-.6,.6,1.8))}
    result=identification.classify(obs,cats)
    assert result['catalog_status']=='ambiguous'
    assert 'predicted motion differs' in result['known_object_check']['summary']


def test_only_lost_orbits_or_partial_coverage_never_become_a_match_or_a_discovery():
    obs=observations(4)
    lost=identification.classify(obs,catalogs(obs,('2020 QN45','2020 QN45',480,5569.65)))
    assert lost['catalog_status']=='ambiguous' and 'too uncertain to rule out: 2020 QN45' in lost['known_object_check']['summary']
    cats=catalogs(obs,('1','One',.1));cats['exp3']=[]
    partial=identification.classify(obs,cats)
    assert partial['catalog_status']=='ambiguous' and '3 of 4 exposures' in partial['known_object_check']['summary']


def test_saved_ambiguous_evidence_resolves_without_being_rewritten():
    obs=observations()
    saved={**known.classify(obs,catalogs(obs,('250837','2005 UW143',.1),('2020 QN45','2020 QN45',480,5569.65))),'observations':obs}
    assert saved['catalog_status']=='ambiguous'
    assert identification.resolve(saved)['catalog_status']=='catalog_match' and saved['catalog_status']=='ambiguous'
    unchanged={'catalog_status':'unmatched','catalog_id':None,'observations':obs,'known_object_check':{'state':'complete','matches':[]}}
    assert identification.resolve(unchanged) is unchanged


def test_a_half_arcsecond_match_at_every_exposure_identifies_a_short_arc_discovery():
    obs=observations(10)
    result=identification.classify(obs,catalogs(obs,('2024 WR108','2024 WR108',.16,112655.),('2024 WR105','2024 WR105',386.8,138650.)))
    assert result['catalog_status']=='catalog_match' and result['catalog_name']=='2024 WR108'
    loose=identification.classify(obs,catalogs(obs,('2024 WR108','2024 WR108',1.2,112655.)))
    assert loose['catalog_status']=='ambiguous' and 'looser than 0.5' in loose['known_object_check']['summary']


def test_one_object_listed_by_number_and_by_designation_is_one_identity():
    # SkyBoT listed 2006 BJ199 under its number at one exposure and its
    # designation at the others; that is one object, not two close ones.
    obs=observations(5)
    cats={o['exposure']:[row('812934' if i==0 else '2006 BJ199','2006 BJ199',o,.1)] for i,o in enumerate(obs)}
    result=identification.classify(obs,cats)
    assert result['catalog_status']=='catalog_match' and result['catalog_id']=='812934'
    item,=result['known_object_check']['identities']
    assert item['exposures']==5 and set(item['aliases'])=={'812934','2006 BJ199'}
    # Different objects still compete.
    assert identification.classify(obs,catalogs(obs,('1','One',.1),('2','Two',.2)))['catalog_status']=='ambiguous'
