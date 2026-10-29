"""Exercise real upstream controls and guard statistical interpretation."""
import copy
import importlib.util
import json
from pathlib import Path
import sys
import unittest

import numpy as np

spec=importlib.util.spec_from_file_location('moon_fixture',Path(__file__).with_name('test-moons-inference.py'))
fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
from app.moons.calibration import control_curve,selection_score,summarize,interval,summarize_diagnostics
from app.moons.measurements import measure_curve
from app.moons.inference import joint_groups,evaluate,search


class Calibration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.curve=fixture.physical_fixture(moon=False)
        cls.measurement=measure_curve(cls.curve,fixture.TARGET)

    def test_injection_precedes_location_detrending_and_joint_fit(self):
        original=self.curve['flux'].copy()
        injected=control_curve(self.curve,self.measurement,seed=42,planet=fixture.PLANET,moon=fixture.MOON)
        null=control_curve(self.curve,self.measurement,seed=42,planet=fixture.PLANET)
        self.assertTrue(np.array_equal(self.curve['flux'],original))
        self.assertTrue(np.array_equal(injected['time'],self.curve['time']))
        np.testing.assert_array_equal(injected['flux'],control_curve(self.curve,self.measurement,
            seed=42,planet=fixture.PLANET,moon=fixture.MOON)['flux'])
        result=measure_curve(injected,fixture.TARGET)
        groups,_=joint_groups([injected],[result])
        self.assertGreater(evaluate(groups,fixture.PLANET)-evaluate(groups,fixture.PLANET,fixture.MOON),500)
        null_result=measure_curve(null,fixture.TARGET)
        null_groups,_=joint_groups([null],[null_result])
        self.assertLess(evaluate(null_groups,fixture.PLANET)/sum(len(g['time']) for g in null_groups),1.1)
        self.assertEqual(injected['metadata']['control']['kind'],'injection')
        self.assertEqual(len(injected['metadata']['control']['segments']),8)
        self.assertNotEqual(result['run_key'],self.measurement['run_key'])

    def test_physical_injection_reenters_timing_and_origami_search(self):
        from app.moons.indicators import combine_measurements
        from app.moons.origami import scan
        curve=fixture.physical_fixture(events=24,moon=False)
        original=measure_curve(curve,fixture.TARGET)
        moon={**fixture.MOON,'radius_ratio':.015,'period':2.7}
        outputs=[]
        for injection in (None,moon):
            trial=control_curve(curve,original,seed=42,planet=fixture.PLANET,moon=injection)
            measurement=measure_curve(trial,fixture.TARGET)
            indicators=combine_measurements([measurement])
            outputs.append(scan([trial],[measurement],indicators))
        self.assertLess(outputs[0]['best']['delta_chi2'],20)
        self.assertGreater(outputs[1]['best']['delta_chi2'],100)
        self.assertAlmostEqual(outputs[1]['best']['mass_ratio'],moon['mass_ratio'],delta=.006)

    def test_method_controls_use_maximum_scores_and_matching_trials(self):
        def result(score):return {'indicators':{'timing':{'spectrum':[[3.,score,.2],[4.,score/2,.1]]}},
                                 'origami':{'best':{'delta_chi2':score}}}
        trials=[{'id':str(i),'state':'complete','procedure':'p','input_set':'data','kind':'null','result':result(i)} for i in range(4)]
        trials.append({**trials[0],'id':'wrong-source','input_set':'other'})
        trials.append(trials[0])
        summary=summarize_diagnostics(result(20),trials,procedure='p',input_set='data')
        timing=next(row for row in summary['methods'] if row['method']=='timing')
        self.assertEqual(timing['null_trials'],4)
        self.assertEqual(timing['empirical_tail_probability'],.2)
        self.assertEqual(timing['reference_score'],20)

    def test_real_control_reenters_the_same_bounded_search(self):
        null=control_curve(self.curve,self.measurement,seed=9,planet=fixture.PLANET)
        result=measure_curve(null,fixture.TARGET)
        groups,_=joint_groups([null],[result])
        fitted=search(groups,[result],budget=180,seed=11)
        self.assertEqual(fitted['budget'],180)
        self.assertFalse(fitted['moon_confirmed'])
        self.assertEqual(fitted['held_out_cycles'],[7])
        self.assertTrue(selection_score(fitted) is None or selection_score(fitted)<10)
        json.dumps(fitted,allow_nan=False)

    def test_finite_controls_do_not_create_false_certainty(self):
        fit={'state':'search-budget-reached','baseline':{'converged':True},
             'held_out':{'state':'evaluated','delta_chi2':20},'delta_bic':30}
        trials=[]
        for i in range(4):
            trials.append({'id':str(i),'state':'complete','procedure':'p','input_set':'d',
                           'kind':'null','fit':{**fit,'delta_bic':i}})
        cell={'radius_ratio':[.02,.03],'period_days':[1,2]}
        trials.extend({'id':str(i+4),'state':'complete','procedure':'p','input_set':'d',
            'kind':'injection','cell':cell,'fit':{**fit,'delta_bic':value}} for i,value in enumerate([1,20,25,40]))
        trials.append(copy.deepcopy(trials[0]))
        trials.append({**trials[0],'id':'different-budget','procedure':'stronger-search'})
        result=summarize(fit,trials,procedure='p',input_set='d')
        self.assertEqual(result['null']['empirical_tail_probability'],.2)
        self.assertGreater(result['null']['binomial_interval_95'][1],.5)
        self.assertEqual(result['sensitivity'][0]['recovery_fraction'],.75)
        self.assertEqual(result['rejected_or_duplicate_trials'],2)
        self.assertFalse(result['moon_confirmed'])
        self.assertIsNone(selection_score({**fit,'held_out':{'state':'evaluated','delta_chi2':-1}}))
        self.assertEqual(interval(0,100)[0],0)
        self.assertGreater(interval(0,100)[1],0)
        self.assertEqual(summarize(fit,[],procedure='p',input_set='d')['null']['state'],'pending')


if __name__=='__main__':
    unittest.main(verbosity=2)
