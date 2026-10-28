"""Recover injected transit variations; preserve interrupted measurement work."""
import copy
import json
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'services/worker'))
from app.moons.model import planet_flux
from app.moons.measurements import measure_curve, transit_duration
from app.moons.indicators import combine_measurements, shadow_scan

PLANET=dict(period=5.,epoch=100.,a_rs=12.,radius_ratio=.1,impact=.3,q1=.36,q2=.3,eccentricity=0.,omega=90.)
TARGET=dict(id='synthetic',name='Synthetic validation planet',parameters=dict(pl_orbper=5.,pl_tranmid=2457100.,
    pl_tranmid_systemref='BJD-TDB',pl_trandur=3.4,pl_ratdor=12.,pl_ratror=.1,pl_imppar=.3,
    pl_orbeccen=0.,pl_orblper=90.,st_rad=1.,pl_bmasse=317.8))


def synthetic(*,events=12,variations=False,shadow=False,seed=42):
    times=[];fluxes=[];truth=[]
    rng=np.random.default_rng(seed)
    for k in range(events):
        t=np.arange(-.35,.35,120/86400)+100+5*k
        shift=60*np.sin(2*np.pi*k/3.1)/86400 if variations else 0.
        stretch=1+.04*np.cos(2*np.pi*k/3.1) if variations else 1.
        radius=.1*(1+.015*np.sin(2*np.pi*k/3.1+.5)) if variations else .1
        p={**PLANET,'epoch':0.,'radius_ratio':radius}
        f=planet_flux((t-100-5*k-shift)/stretch,p,120/stretch)
        f*=1+.0005*(t-(100+5*k))
        if shadow:
            f-=.0015*(abs(t-(100+5*k+.19))<.018)
        f+=rng.normal(0,.00025,len(t))
        times.append(t);fluxes.append(f)
        truth.append({'cycle':k,'midpoint':100+5*k+shift,'duration':transit_duration(p)*stretch*24,'radius':radius})
    t=np.concatenate(times);f=np.concatenate(fluxes)
    return {'time':t,'flux':f,'raw':f.copy(),'error':np.full(len(t),.00025),
            'sector':np.ones(len(t)),'metadata':{'sector':1,'exposure_seconds':120}},truth


class MoonsMeasurements(unittest.TestCase):
    def test_recover_midpoints_duration_and_radius_variations(self):
        curve,truth=synthetic(variations=True)
        result=measure_curve(curve,TARGET)
        self.assertEqual(len(result['events']),len(truth))
        timing=[];duration=[];radius=[]
        for fitted,expected in zip(result['events'],truth):
            self.assertEqual(fitted['state'],'measured')
            timing.append((fitted['midpoint_btjd']-expected['midpoint'])*86400)
            duration.append(fitted['duration_hours']-expected['duration'])
            radius.append(fitted['radius_ratio']-expected['radius'])
            self.assertGreater(fitted['midpoint_error_seconds'],0)
        self.assertLess(np.sqrt(np.mean(np.square(timing))),18)
        self.assertLess(np.sqrt(np.mean(np.square(duration))),.035)
        self.assertLess(np.sqrt(np.mean(np.square(radius))),.002)
        indicators=combine_measurements([result])
        self.assertEqual(indicators['state'],'indicators')
        for name in ('timing','duration','radius'):
            self.assertGreater(indicators[name]['peaks'][0]['delta_chi2'],20)
            self.assertAlmostEqual(indicators[name]['peaks'][0]['period_in_planet_orbits'],3.1,delta=.3)
        self.assertFalse(indicators['moon_confirmed'])

    def test_resume_does_not_repeat_completed_transits(self):
        curve,_=synthetic(events=6)
        saved=[]
        def interrupt(value):
            if 'checkpoint' not in value:return
            saved.append(copy.deepcopy(value['checkpoint']))
            if len(saved)==3:raise InterruptedError('tab closed')
        with self.assertRaises(InterruptedError):
            measure_curve(curve,TARGET,emit=interrupt)
        continued=[]
        result=measure_curve(curve,TARGET,checkpoint=saved[-1],emit=lambda value:continued.append(value))
        reference=measure_curve(curve,TARGET)
        # Three remaining initial fits, a shared-shape refinement checkpoint,
        # then six intentional final fits. No completed initial fit is repeated.
        self.assertEqual(len([value for value in continued if 'checkpoint' in value]),10)
        self.assertEqual(result,reference)
        changed={**curve,'flux':curve['flux']+.0001}
        with self.assertRaisesRegex(ValueError,'different inputs'):
            measure_curve(changed,TARGET,checkpoint=saved[-1])

    def test_shadow_lane_is_independent_of_timing_indicator(self):
        curve,_=synthetic(events=7,shadow=True)
        result=measure_curve(curve,TARGET)
        shadows=shadow_scan(curve,result)
        self.assertGreater(shadows['trials'],0)
        self.assertGreater(shadows['peaks'][0]['formal_snr'],10)
        self.assertAlmostEqual(shadows['peaks'][0]['offset_hours'],.19*24,delta=.5)
        self.assertIn('not search trials',shadows['calibration'])

    def test_unqualified_and_duplicate_events_do_not_inflate_sample(self):
        curve,_=synthetic(events=5)
        result=measure_curve(curve,TARGET)
        twice=combine_measurements([result,copy.deepcopy(result)])
        self.assertEqual(twice['usable_event_count'],5)
        self.assertEqual(len(twice['duplicate_epoch_measurements']),5)
        flagged=copy.deepcopy(result)
        for event in flagged['events']:event['state']='flagged'
        self.assertEqual(combine_measurements([flagged])['state'],'insufficient-events')

    def test_unknown_catalogue_time_scale_is_only_a_locator(self):
        curve,_=synthetic(events=5)
        target=copy.deepcopy(TARGET)
        target['parameters']['pl_tranmid_systemref']='HJD'
        target['parameters']['pl_tranmid']+=.02
        result=measure_curve(curve,target)
        self.assertFalse(result['location']['catalogue_epoch_is_measurement'])
        self.assertAlmostEqual(result['events'][0]['midpoint_btjd'],100.,delta=30/86400)
        json.dumps(result,allow_nan=False)


if __name__=='__main__':
    unittest.main(verbosity=2)
