"""Injected signals, gaps and aliases for the complementary analysis outputs."""
import importlib.util
from pathlib import Path
import unittest
import numpy as np

spec=importlib.util.spec_from_file_location('measurement_fixture',Path(__file__).with_name('test-moons-measurements.py'))
fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
from app.moons.model import planet_flux
from app.moons.measurements import transit_duration
from app.moons.indicators import combine_measurements, period_scan
from app.moons.origami import scan


def injected(*,moon=True,seed=7):
    planet={**fixture.PLANET,'period':15.,'a_rs':25.}
    duration=transit_duration(planet);ratio=.04
    rng=np.random.default_rng(seed);times=[];fluxes=[];events=[]
    epochs=np.asarray([0,1,2,3,7,8,9,10,15,16,17,18])
    offsets=.006*np.sin(2*np.pi*epochs/3.4)
    # Remove the linear component: the reference ephemeris cannot measure it.
    x=np.column_stack([np.ones(len(epochs)),epochs]);offsets-=x@np.linalg.lstsq(x,offsets,rcond=None)[0]
    for cycle,offset in zip(epochs,offsets):
        center=100.+15*cycle;t=np.arange(center-.45,center+.45,120/86400)
        flux=planet_flux(t,{**planet,'epoch':center+offset},120,subsamples=7)
        if moon:flux-=.0008*(np.abs(t-(center-offset/ratio))<duration/2)
        flux+=rng.normal(0,.0002,len(t));times.extend(t);fluxes.extend(flux)
        events.append({'cycle':int(cycle),'sector':1,'state':'measured','midpoint_btjd':center+offset,
            'midpoint_error_seconds':1.7,'duration_hours':duration*24,'duration_error_hours':.001,
            'radius_ratio':.1,'radius_error':.001,'depth_ppm':10000.,'depth_error_ppm':200.,
            'stretch':1.,'baseline':[1.,0.],'baseline_center_btjd':center,'baseline_half_days':.45,
            'noise_variance_scale':1.,'red_noise_beta':1.,'integration_samples':7,'outside_scatter_ppm':200.})
    t=np.asarray(times);f=np.asarray(fluxes)
    curve={'time':t,'observed_time':t.copy(),'flux':f,'raw':f.copy(),'error':np.full(len(t),.0002),
           'sector':np.ones(len(t)),'metadata':{'sector':1,'exposure_seconds':120}}
    measurement={'target':'synthetic','planet':planet,'sector':1,'events':events}
    return curve,measurement,ratio


class Methods(unittest.TestCase):
    def test_origami_recovers_moving_dips_with_gaps(self):
        curve,m,ratio=injected()
        result=scan([curve],[m],combine_measurements([m]))
        self.assertEqual(result['state'],'screened')
        self.assertAlmostEqual(result['best']['mass_ratio'],ratio,delta=.007)
        self.assertGreater(result['best']['delta_chi2'],100)
        self.assertGreater(result['best']['transits'],3)
        self.assertTrue(result['fold']['points'])
        self.assertTrue(result['residual_stack']['points'])
        self.assertFalse(result['moon_confirmed'])
        self.assertIn('null',result['calibration'])

    def test_timing_signal_without_a_moon_dip_does_not_make_a_strong_origami_signal(self):
        curve,m,_=injected(moon=False)
        result=scan([curve],[m],combine_measurements([m]))
        self.assertLess(result['best']['delta_chi2'],20)

    def test_no_fabricated_curve_when_measurements_are_missing(self):
        curve,m,_=injected();m['events']=m['events'][:2]
        result=scan([curve],[m],combine_measurements([m]))
        self.assertEqual(result['state'],'insufficient-events')
        self.assertEqual(result['scan'],[])

    def test_periodogram_matches_direct_weighted_fit_and_records_sampling(self):
        x=np.array([0,1,2,4,5,12,13,14,20,21,23,25],float)
        y=2*np.sin(2*np.pi*x/3.4);error=np.linspace(.1,.3,len(x))
        result=period_scan(x,y,error,linear=True)
        self.assertAlmostEqual(result['peaks'][0]['period_in_planet_orbits'],3.4,delta=.2)
        self.assertEqual(len(result['spectrum']),result['frequencies_tested'])
        self.assertTrue(all(0<=row[2]<=1+1e-12 for row in result['spectrum']))
        self.assertEqual(len(result['fold']['points']),len(x))
        period,power,_=max(result['spectrum'],key=lambda row:row[1])
        centered=x-x.mean();base=np.column_stack([np.ones(len(x)),centered])
        design=np.column_stack([base,np.sin(2*np.pi*centered/period),np.cos(2*np.pi*centered/period)])
        def chi2(matrix):
            coef=np.linalg.lstsq(matrix/error[:,None],y/error,rcond=None)[0]
            return np.sum(((y-matrix@coef)/error)**2)
        self.assertAlmostEqual(power,chi2(base)-chi2(design),places=8)

    def test_sector_local_cycle_ids_do_not_merge_distinct_transits(self):
        _,m,_=injected()
        other={**m,'sector':2,'events':[{**e,'sector':2,'midpoint_btjd':e['midpoint_btjd']+15*50} for e in m['events']]}
        combined=combine_measurements([m,other])
        self.assertEqual(combined['usable_event_count'],24)
        self.assertEqual(combined['duplicate_epoch_measurements'],[])


if __name__=='__main__':unittest.main()
