"""Physical joint fits, deterministic continuation and explicit limitations."""
import copy
import json
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'services/worker'))
from app.moons.inference import differential_search, joint_groups, search, evaluate
from app.moons.model import planet_flux, moon_flux, moon_geometry, SOLAR_RADIUS, EARTH_MASS
from app.moons.measurements import measure_curve

PLANET=dict(period=15.,epoch=100.,a_rs=25.,radius_ratio=.1,impact=.3,q1=.36,q2=.3,
    eccentricity=0.,omega=90.,stellar_radius_m=SOLAR_RADIUS,planet_mass_kg=317.8*EARTH_MASS)
MOON=dict(mass_ratio=.03,radius_ratio=.035,period=1.8,phase=.31,inclination=87.,
    node=0.,eccentricity=0.,omega=0.)
TARGET=dict(id='synthetic',name='Synthetic joint validation planet',parameters=dict(
    pl_orbper=15.,pl_tranmid=2457100.,pl_tranmid_systemref='BJD-TDB',pl_trandur=5.,
    pl_ratdor=25.,pl_ratror=.1,pl_imppar=.3,pl_orbeccen=0.,pl_orblper=90.,st_rad=1.,pl_bmasse=317.8))


def physical_fixture(*,events=8,moon=True,seed=36):
    rng=np.random.default_rng(seed)
    time=np.concatenate([100+15*k+np.arange(-.55,.55,300/86400) for k in range(events)])
    flux=moon_flux(time,PLANET,MOON,300) if moon else planet_flux(time,PLANET,300)
    flux+=rng.normal(0,150e-6,len(time))
    return {'time':time,'flux':flux,'raw':flux.copy(),'error':np.full(len(time),150e-6),
        'sector':np.ones(len(time)), 'metadata':{'sector':1,'exposure_seconds':300}}


class JointInference(unittest.TestCase):
    def test_missing_catalogue_epoch_does_not_merge_distinct_campaign_orbits(self):
        from app.moons.measurements import measure_curve
        import copy
        target=copy.deepcopy(TARGET);target['parameters']['pl_tranmid']=None
        first=physical_fixture(moon=False,events=4)
        second={**first,'time':first['time']+150.,'sector':np.full(len(first['time']),-2),
            'metadata':{**first['metadata'],'sector':-2}}
        measurements=[measure_curve(first,target),measure_curve(second,target)]
        groups,_=joint_groups([first,second],measurements)
        self.assertEqual(len({group['cycle'] for group in groups}),8)
        self.assertEqual(len({group['source_cycle'] for group in groups}),4)

    def test_resume_preserves_rng_and_never_recomputes_evaluations(self):
        calls=[];saved=[]
        def objective(x):
            calls.append(x.copy())
            return np.sum((x-.37)**2)
        def stop(value):
            saved.append(copy.deepcopy(value['checkpoint']))
            if value['evaluations']==96:raise InterruptedError('worker paused')
        with self.assertRaises(InterruptedError):
            differential_search(objective,4,budget=224,seed=77,emit=stop)
        self.assertEqual(len(calls),96)
        # Exercise the real JSON.parse/stringify boundary used by the web API.
        import subprocess
        transferred=json.loads(subprocess.check_output(['node','-e',
            "let s='';process.stdin.on('data',x=>s+=x);process.stdin.on('end',()=>process.stdout.write(JSON.stringify(JSON.parse(s))));"],
            input=json.dumps(saved[-1]),text=True))
        self.assertEqual(transferred['rng'],saved[-1]['rng'])
        self.assertIsInstance(transferred['rng']['state']['state'],str)
        calls.clear()
        continued=differential_search(objective,4,budget=224,seed=77,checkpoint=transferred)
        self.assertEqual(len(calls),128)
        reference=differential_search(objective,4,budget=224,seed=77)
        self.assertEqual(continued,reference)
        extended=differential_search(objective,4,budget=320,seed=77,checkpoint=continued['state'])
        self.assertEqual(extended,differential_search(objective,4,budget=320,seed=77))
        json.dumps(extended,allow_nan=False)

    def test_joint_fit_scores_original_all_event_photometry(self):
        curve=physical_fixture()
        measurements=measure_curve(curve,TARGET)
        groups,coverage=joint_groups([curve],[measurements])
        self.assertEqual(coverage['transit_windows'],8)
        self.assertEqual(len({g['cycle'] for g in groups}),8)
        # Injected model is evaluated against original data, independently of
        # the biased planet-only midpoints. Its signal survives preparation.
        self.assertGreater(evaluate(groups,PLANET)-evaluate(groups,PLANET,MOON),100)
        self.assertLess(evaluate(groups,PLANET,MOON)/coverage['points'],1.1)
        duplicate,again=joint_groups([curve,curve],[measurements,measurements])
        self.assertEqual(again['duplicate_cadences_omitted'],coverage['points'])
        self.assertEqual(again['points'],coverage['points'])
        self.assertEqual(len(duplicate),len(groups))

    def test_budget_exit_and_heldout_are_honest(self):
        curve=physical_fixture()
        measurements=measure_curve(curve,TARGET)
        groups,_=joint_groups([curve],[measurements])
        saved=[]
        result=search(groups,[measurements],budget=180,seed=11,
            emit=lambda value:saved.append(copy.deepcopy(value['checkpoint'])) if 'checkpoint' in value else None)
        self.assertEqual(result['state'],'search-budget-reached')
        self.assertFalse(result['moon_confirmed'])
        self.assertEqual(result['held_out_cycles'],[7])
        self.assertEqual(result['training_cycles'],list(range(7)))
        self.assertEqual(result['held_out']['state'],'evaluated')
        self.assertEqual(result,search(groups,[measurements],budget=180,seed=11,checkpoint=saved[-1]))
        changed=copy.deepcopy(groups);changed[0]['flux'][0]+=.001
        with self.assertRaisesRegex(ValueError,'different inputs'):
            search(changed,[measurements],budget=180,seed=11,checkpoint=saved[-1])
        json.dumps(result,allow_nan=False)

    def test_missing_physical_prior_and_short_baseline_are_not_negative_detections(self):
        curve=physical_fixture(events=3)
        target=copy.deepcopy(TARGET);target['parameters']['pl_bmasse']=None
        measurement=measure_curve(curve,target)
        groups,_=joint_groups([curve],[measurement])
        self.assertEqual(search(groups,[measurement])['state'],'physical-priors-needed')
        self.assertEqual(search(groups[:2],[measurement])['state'],'insufficient-transits')


if __name__=='__main__':
    unittest.main(verbosity=2)
