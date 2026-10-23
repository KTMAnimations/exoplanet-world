import json
import os
import platform
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from astropy.timeseries.periodograms.bls import methods
from app.discovery import bls, bls_metal


@unittest.skipUnless(sys.platform=='darwin' and platform.machine()=='arm64','Apple Metal integration test')
class MetalParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.env=patch.dict(os.environ,{'EXOPLANET_WORLD_WORK_ROOT':cls.temp.name});cls.env.start()
        bls.kernel.cache_clear()
        bls_metal.kernel.cache_clear()
        cls.gpu=bls_metal.kernel()
        if cls.gpu is None: raise AssertionError('Metal test host must exercise the real GPU')

    @classmethod
    def tearDownClass(cls):
        bls.kernel.cache_clear();bls_metal.kernel.cache_clear();cls.env.stop();cls.temp.cleanup()

    def compare(self,args):
        expected=methods.bls_fast(*args);actual=self.gpu(*args)
        for i,(a,b) in enumerate(zip(expected,actual)):
            mask=slice(None) if i==0 else np.isfinite(expected[0])
            np.testing.assert_array_equal(a[mask],b[mask],err_msg=f'output {i}')

    def test_random_gapped_duplicate_and_constant_flux_all_outputs(self):
        rng=np.random.default_rng(719)
        for seed in range(8):
            t=np.sort(rng.uniform(0,[27,120,1200][seed%3],500+seed*137));t=np.sort(np.r_[t,t[::19]])
            y=rng.normal(0,.01,len(t));w=1/rng.uniform(.001,.1,len(t))**2
            if seed==0:y[:]=0
            p=np.r_[rng.uniform(.5,30,173),.5,1.,2.,15.,30.]
            for oversample,objective in [(10,False),(20,False),(10,True)]:
                with self.subTest(seed=seed,oversample=oversample,objective=objective):
                    self.compare((t,y,w,p,np.array([.02,.04,.125]),oversample,objective))

    def test_cycle_boundaries_and_extreme_weights(self):
        rng=np.random.default_rng(33)
        for period in [.5,.7363,1.,np.pi,13.125,19.999999]:
            boundary=np.arange(0,2000,7,dtype=float)*period
            t=np.sort(np.r_[boundary,np.nextafter(boundary,-np.inf),np.nextafter(boundary,np.inf),boundary+.0001]);t-=t.min()
            p=np.array([np.nextafter(period,0),period,np.nextafter(period,np.inf)])
            y=rng.normal(0,1,len(t));w=rng.uniform(.5,1.5,len(t))
            for scale in [1e-100,1.,1e100]:
                self.compare((t,y*scale,w/scale**2,p,np.array([.02,.1]),20,False))

    def test_wrapper_really_uses_gpu_and_retains_all_fields(self):
        rng=np.random.default_rng(8);t=np.arange(1000)*.02;y=rng.normal(1,.001,len(t));e=np.full(len(t),.001)
        p=np.linspace(.5,12,4096)
        with patch.dict(os.environ,{'EXOPLANET_WORLD_DISCOVERY_BLS_BACKEND':'metal'}),patch.object(bls_metal,'_failed',False):
            model=bls.BoxLeastSquares(t,y,e);actual=model.power(p,[.05,.1],objective='snr')
        expected=bls.AstropyBLS(t,y,e).power(p,[.05,.1],objective='snr')
        self.assertEqual(model.execution,'metal-exact-binary64-v1')
        for key in expected:
            if key=='objective':self.assertEqual(actual[key],expected[key])
            else:np.testing.assert_array_equal(actual[key],expected[key],err_msg=key)

    def test_bounded_tiles_and_duration_ties_keep_global_order(self):
        rng=np.random.default_rng(52);t=np.arange(1000)*.02;y=rng.normal(0,.01,len(t));w=np.ones(len(t))*1e4
        periods=np.r_[np.linspace(.5,29,2100),np.linspace(29,.5,100)]
        self.compare((t,y,w,periods,np.array([.02,.02001,.1]),20,False))


class MetalFallback(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.env=patch.dict(os.environ,{'EXOPLANET_WORLD_WORK_ROOT':self.temp.name,'EXOPLANET_WORLD_DISCOVERY_BLS_BACKEND':'metal'})
        self.env.start();self.addCleanup(self.env.stop)
        bls_metal.qualification.cache_clear();self.addCleanup(bls_metal.qualification.cache_clear)
        self.args=(np.arange(500)*.01,np.zeros(500),np.ones(500),np.linspace(.5,12,4096),np.array([.05,.1]),10,False)

    def test_unqualified_auto_and_cpu_never_initialize_gpu(self):
        for mode in ['auto','cpu','invalid']:
            with patch.dict(os.environ,{'EXOPLANET_WORLD_DISCOVERY_BLS_BACKEND':mode}),patch.object(bls_metal,'kernel',side_effect=AssertionError('GPU initialized')):
                self.assertIsNone(bls_metal.try_run(*self.args))

    def test_small_or_oversized_batches_stay_cpu(self):
        for p,d in [(np.arange(1,30),np.array([.05])),(np.linspace(1,30,4096),np.array([.0001]))]:
            args=(*self.args[:3],p,d,10,False)
            with patch.object(bls_metal.sys,'platform','darwin'),patch.object(bls_metal.platform,'machine',return_value='arm64'),patch.object(bls_metal,'kernel',side_effect=AssertionError('GPU initialized')):
                self.assertIsNone(bls_metal.try_run(*args))

    def test_device_busy_returns_immediately_without_initializing(self):
        from app.discovery.network import file_lock
        with patch.object(bls_metal.sys,'platform','darwin'),patch.object(bls_metal.platform,'machine',return_value='arm64'),patch.object(bls_metal,'kernel',side_effect=AssertionError('GPU initialized')):
            with file_lock('bls-metal-device',timeout=0):
                self.assertIsNone(bls_metal.try_run(*self.args))

    def test_failure_falls_back_and_does_not_repeat(self):
        with patch.object(bls_metal.sys,'platform','darwin'),patch.object(bls_metal.platform,'machine',return_value='arm64'),patch.object(bls_metal,'_failed',False),patch.object(bls_metal,'kernel',return_value=None) as loader:
            self.assertIsNone(bls_metal.try_run(*self.args));self.assertIsNone(bls_metal.try_run(*self.args));self.assertEqual(loader.call_count,1)

    def test_qualification_requires_matching_identity_exactness_and_speed(self):
        path=bls_metal.profile_path();path.parent.mkdir(parents=True,exist_ok=True)
        good={'schema':1,'identity':bls_metal.profile_identity(),'exact_outputs':True,'enabled':True,'pool_speedup':1.1,
              'gpu_exercised':True,'repeats':3,'paired_wins':3,'device':'Test GPU'}
        for bad in [{'identity':'old'},{'exact_outputs':False},{'enabled':False},{'pool_speedup':1.01},{'repeats':1},
                    {'paired_wins':2},{'gpu_exercised':False},{'pool_speedup':float('inf')},{'schema':2}]:
            path.write_text(json.dumps({**good,**bad}));bls_metal.qualification.cache_clear();self.assertIsNone(bls_metal.qualification())
        for malformed in ['[]','null','not json']:
            path.write_text(malformed);bls_metal.qualification.cache_clear();self.assertIsNone(bls_metal.qualification())
        path.write_text(json.dumps(good));bls_metal.qualification.cache_clear();self.assertEqual(bls_metal.qualification(),good)


if __name__=='__main__':unittest.main()
