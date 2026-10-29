"""Legacy display recovery: integrity, cache eviction, single-flight and no fits."""
import copy
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'services/worker'))
from app.moons.store import Store,identity
from app.moons.cache import Cache
from app.moons.archive import normalised_key,DECODER_VERSION
from app.moons.plots import Plots,recover
from app.moons.measurements import measure_curve
spec=importlib.util.spec_from_file_location('measurement_fixture',Path(__file__).with_name('test-moons-measurements.py'))
fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)

class Recovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.curve,_=fixture.synthetic(events=3)
        cls.product={'product_key':identity('product'),'target_name':'123','t_exptime':120,'sequence_number':1}
        cls.curve['metadata'].update(decoder=DECODER_VERSION,raw_sha256=identity('raw'),product=cls.product)
        cls.measurement=measure_curve(cls.curve,fixture.TARGET)

    def setUp(self):
        directory=tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup)
        self.clock=[100.]
        self.store=Store(directory.name,clock=lambda:self.clock[0]);self.cache=Cache(self.store,budget_bytes=64*1024**2,free_bytes=0,ttl_seconds=60)
        self.input=normalised_key(self.product)
        self.specification={'configuration':{'products':[{'input':self.input,'product':self.product}],'companions':[]}}
        self.result={'measurement':copy.deepcopy(self.measurement),'inputs':[self.input]}
        self.seed()

    def seed(self):
        output=io.BytesIO();np.savez_compressed(output,**{k:v for k,v in self.curve.items() if k!='metadata'},metadata=np.asarray(json.dumps(self.curve['metadata'])))
        reservation=self.cache.reserve(self.input,1024**2)
        if reservation['state']=='download':self.cache.install(reservation,[output.getvalue()])

    def test_original_flux_and_saved_fit_survive_without_reoptimization(self):
        original=copy.deepcopy(self.result)
        with patch('app.moons.measurements.least_squares',side_effect=AssertionError('No new scientific fitting')):
            artifact=recover(self.cache,self.specification,self.result)
        self.assertEqual(self.result,original)
        self.assertEqual(artifact['source_sha256'],identity('raw'))
        self.assertEqual(len(artifact['review_curves']['events']),3)
        for plot,event in zip(artifact['review_curves']['events'],self.measurement['events']):
            self.assertEqual(plot['original_points'],event['points'])
            self.assertEqual(sum(p[5] for p in plot['points']),event['points'])
            self.assertLess(min(p[2] for p in plot['points']),.995)

    def test_legacy_decoder_identity_recovers_using_checksum_verified_current_cache(self):
        old=identity({'decoder':'moons-tess-input-1','product':self.product['product_key']})
        self.specification['configuration']['products'][0]['input']=old
        self.result['inputs']=[old];self.result['measurement']['input']['decoder']='moons-tess-input-1'
        with patch('app.moons.measurements.least_squares',side_effect=AssertionError('No refitting history')):
            artifact=recover(self.cache,self.specification,self.result)
        self.assertEqual(len(artifact['review_curves']['events']),3)

    def test_checksum_and_window_mismatches_cannot_masquerade_as_original_data(self):
        self.result['measurement']['input']['raw_sha256']=identity('changed')
        with self.assertRaisesRegex(ValueError,'checksum'):recover(self.cache,self.specification,self.result)
        self.result['measurement']=copy.deepcopy(self.measurement)
        self.result['measurement']['events'][0]['points']+=1
        with self.assertRaisesRegex(ValueError,'window'):recover(self.cache,self.specification,self.result)

    def test_unfitted_observations_are_displayed_without_model(self):
        self.result['measurement']['events']=[{'cycle':e['cycle'],'sector':1,'state':'insufficient-data','reason':'Too few uncontaminated cadences.'} for e in self.measurement['events']]
        artifact=recover(self.cache,self.specification,self.result)
        self.assertEqual(len(artifact['review_curves']['events']),3)
        for plot in artifact['review_curves']['events']:
            self.assertFalse(plot['has_fit'])
            self.assertTrue(all(row[2] is None and row[3] is None for row in plot['points']))

    def test_requested_transit_is_recovered_independently_of_display_sampling(self):
        cycle=self.measurement['events'][-1]['cycle']
        artifact=recover(self.cache,self.specification,self.result,cycle)
        self.assertEqual([plot['cycle'] for plot in artifact['review_curves']['events']],[cycle])
        self.assertEqual(len(self.result['measurement']['events']),3)
        with self.assertRaises(KeyError):recover(self.cache,self.specification,self.result,100000)

    def test_unfitted_transit_in_mixed_sector_does_not_reuse_fitted_only_preview(self):
        event=self.result['measurement']['events'][0]
        cycle=event['cycle']
        self.result['measurement']['events'][0]={'cycle':cycle,'sector':1,'state':'insufficient-data','reason':'Too few uncontaminated cadences.'}
        owner=self
        class Records:
            def task(self,run):return {'state':'complete','stage':'measure','specification':owner.specification}
            def result(self,run):return owner.result
        plots=Plots(Records(),self.cache);self.addCleanup(plots.close)
        run=identity('mixed')
        plots.request(run)
        for job in list(plots.jobs.values()):job.result(timeout=10)
        self.assertEqual(len(plots.request(run)['review_curves']['events']),2)
        plots.request(run,cycle)
        for job in list(plots.jobs.values()):job.result(timeout=10)
        recovered=plots.request(run,cycle)['review_curves']['events']
        self.assertEqual(len(recovered),1);self.assertEqual(recovered[0]['cycle'],cycle)
        self.assertFalse(recovered[0]['has_fit'])

    def test_single_flight_bounded_jobs_cached_reopen_and_eviction(self):
        owner=self
        class Records:
            def task(self,run):return {'state':'complete','stage':'measure','specification':owner.specification}
            def result(self,run):return owner.result
        plots=Plots(Records(),self.cache);self.addCleanup(plots.close)
        entered,release=threading.Event(),threading.Event()
        self.addCleanup(release.set)
        def blocked(*args):
            entered.set();self.assertTrue(release.wait(5))
            return recover(*args)
        run=identity('run')
        with patch('app.moons.plots.recover',side_effect=blocked) as build:
            self.assertEqual(plots.request(run)['state'],'preparing');self.assertTrue(entered.wait(5))
            for _ in range(10):self.assertEqual(plots.request(run)['state'],'preparing')
            plots.request(identity('second'));plots.request(identity('third'))
            self.assertEqual(len(plots.jobs),2)
            release.set()
            for job in list(plots.jobs.values()):job.result(timeout=10)
            first=plots.request(run);self.assertEqual(first['state'],'ready')
            self.assertEqual(plots.request(run),first)
            self.assertEqual(build.call_count,2)
        self.clock[0]+=61;self.cache.trim()
        self.assertEqual(self.cache.summary()['stored_bytes'],0)
        self.seed()
        self.assertEqual(plots.request(run)['state'],'preparing')
        for job in list(plots.jobs.values()):job.result(timeout=10)
        self.assertEqual(plots.request(run),first)
        self.assertEqual(self.result['measurement'],self.measurement)

    def test_failures_release_reservations_and_allow_retry(self):
        class Records:
            def task(_self,run):return {'state':'complete','stage':'measure','specification':self.specification}
            def result(_self,run):return self.result
        plots=Plots(Records(),self.cache);self.addCleanup(plots.close)
        run=identity('run')
        with patch('app.moons.plots.recover',side_effect=ValueError('checksum mismatch')):
            plots.request(run)
            for job in list(plots.jobs.values()):
                with self.assertRaises(ValueError):job.result(timeout=5)
            with self.assertRaisesRegex(ValueError,'checksum'):plots.request(run)
        self.assertEqual(self.cache.summary()['reserved_bytes'],0)
        plots.request(run)
        for job in list(plots.jobs.values()):job.result(timeout=10)
        self.assertEqual(plots.request(run)['state'],'ready')

if __name__=='__main__':unittest.main(verbosity=2)
