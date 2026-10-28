"""Orbital oracles, exposure checks and native/portable numerical parity."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'services/worker'))
from app.moons.model import planet_flux, moon_flux, moon_geometry, integration_times
from app.moons.vendor.pandoramoon.ellipse import ellipse_ecc
from app.moons.acceleration import ENGINE

PLANET=dict(period=10.,epoch=0.,a_rs=19.5,radius_ratio=.1,impact=.3,q1=.36,q2=.3,
            eccentricity=0.,omega=90.,stellar_radius_m=695700000.,planet_mass_kg=1.8986e27)
MOON=dict(mass_ratio=.01,radius_ratio=.018,period=1.,phase=.07,
          inclination=89.,node=0.,eccentricity=0.,omega=0.)


def fixture():
    time=np.concatenate([np.linspace(-.25,.25,240)+epoch*10 for epoch in [-3,0,2]])
    values=[]
    for radius in [.04,.1,.16]:
        planet={**PLANET,'radius_ratio':radius}
        moon={**MOON,'radius_ratio':min(.012,radius/3)}
        values.append(planet_flux(time,planet,120).tolist())
        values.append(moon_flux(time,planet,moon,120).tolist())
        values.append(moon_flux(time,planet,{**moon,'eccentricity':.4,'omega':47.,'period':1.4},120).tolist())
    return {'engine':ENGINE,'values':values}


class MoonsModel(unittest.TestCase):
    def test_transits_before_catalogue_epoch_are_not_lost(self):
        time=np.linspace(-.3,.3,401)
        reference=planet_flux(time,PLANET,120)
        for epoch in [-101,-3,-1,0,1,11]:
            np.testing.assert_allclose(planet_flux(time+epoch*10,PLANET,120),reference,atol=1e-11,rtol=0)
        self.assertLess(reference.min(),.99)

    def test_eccentric_orbit_against_independent_kepler_oracle(self):
        time=np.linspace(-2,3,2001)
        for e in [.01,.2,.6,.79]:
            mean=2*np.pi*(time-.17)
            eccentric=mean.copy()
            for _ in range(40):
                eccentric-=(eccentric-e*np.sin(eccentric)-mean)/(1-e*np.cos(eccentric))
            anomaly=2*np.arctan2(np.sqrt(1+e)*np.sin(eccentric/2),np.sqrt(1-e)*np.cos(eccentric/2))
            radius=1-e*np.cos(eccentric)
            x,y,_,_=ellipse_ecc(1.,1.,e,.17,0.,0.,90.,time,.01,np.zeros(len(time)),0.)
            np.testing.assert_allclose(x,-radius*np.cos(anomaly)/1.01,atol=2e-12,rtol=0)
            np.testing.assert_allclose(y,-radius*np.sin(anomaly)*np.cos(np.pi/2)/1.01,atol=2e-12,rtol=0)

    def test_circular_limit_keeps_the_same_moon_phase(self):
        time=np.linspace(-.3,.3,501)
        circular=moon_flux(time,PLANET,MOON,120)
        for omega in [0.,47.,180.]:
            tiny_eccentric=moon_flux(time,PLANET,{**MOON,'eccentricity':1e-9,'omega':omega},120)
            np.testing.assert_allclose(tiny_eccentric,circular,atol=1e-10,rtol=0)

    def test_exposure_integration_matches_fine_quadrature(self):
        time=np.linspace(-.11,.11,151)
        coarse=planet_flux(time,PLANET,120,subsamples=15)
        fine_times=integration_times(time,120,31)
        fine=planet_flux(fine_times,PLANET,1e-8,subsamples=1).reshape(-1,31).mean(axis=1)
        np.testing.assert_allclose(coarse,fine,atol=1e-6,rtol=0)

    def test_full_planet_orbit_matches_independent_batman_model(self):
        import batman
        from app.moons.model import limb_darkening
        for a,e,w in [(3.5,0.,90.),(10.,.25,47.),(19.5,0.,90.),(100.,.6,120.)]:
            with self.subTest(a=a,e=e):
                planet={**PLANET,'a_rs':a,'eccentricity':e,'omega':w}
                time=np.linspace(-10/a,10/a,701)
                reference=batman.TransitParams()
                reference.t0=0.;reference.per=10.;reference.rp=.1;reference.a=a
                reference.inc=np.degrees(np.arccos(.3/a*(1+e*np.sin(np.radians(w)))/(1-e*e)))
                reference.ecc=e;reference.w=w
                reference.u=list(limb_darkening(.36,.3));reference.limb_dark='quadratic'
                expected=batman.TransitModel(reference,time).light_curve(reference)
                actual=planet_flux(time,planet,1e-8,subsamples=1)
                np.testing.assert_allclose(actual,expected,atol=2e-7,rtol=0)

    def test_physical_failure_is_explicit_and_no_moon_claim_is_inferred(self):
        for bad in [{'period':.01},{'period':8.},{'mass_ratio':0.},{'radius_ratio':.2}]:
            with self.assertRaises(ValueError):
                moon_flux(np.linspace(-.1,.1,30),PLANET,{**MOON,**bad},120)
        geometry=moon_geometry(PLANET,MOON)
        self.assertIn('not established',geometry['stability'])
        self.assertGreater(geometry['axis_stellar_radii'],geometry['roche_stellar_radii'])

    def test_native_and_portable_model_parity(self):
        reference=fixture()
        env={**os.environ,'EXOPLANET_WORLD_MOONS_PORTABLE':'1'}
        process=subprocess.run([sys.executable,__file__,'--fixture'],env=env,text=True,capture_output=True,check=True,timeout=90)
        portable=json.loads(process.stdout)
        self.assertEqual(portable['engine'],'portable-numpy')
        np.testing.assert_allclose(portable['values'],reference['values'],atol=2e-10,rtol=0)


if __name__=='__main__':
    if '--fixture' in sys.argv:
        print(json.dumps(fixture(),allow_nan=False))
    else:
        unittest.main(verbosity=2)
