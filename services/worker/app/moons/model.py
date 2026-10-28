"""Exposure-integrated planet and physical planet–moon light curves.

Units: BTJD days, stellar radii, kilograms, metres and degrees. Limb darkening
uses Kipping's bounded q1/q2 parametrisation. This wrapper never substitutes a
planet-only curve for an inadmissible moon: the caller receives an explicit error.
"""
from __future__ import annotations

import math
import numpy as np

from .vendor.pandoramoon.occult import occult
from .vendor.pandoramoon.eclipse import eclipse
from .orbits import orbit_xy, satellite_xyz

G = 6.67408e-11  # Match the pinned Pandora implementation.
DAY = 86400.
SOLAR_RADIUS = 695700000.
EARTH_RADIUS = 6371000.
EARTH_MASS = 5.9722e24
SOLAR_MASS = 1.98847e30


def limb_darkening(q1, q2):
    if not (0<=q1<=1 and 0<=q2<=1):
        raise ValueError('Limb-darkening parameters are outside their physical prior.')
    root = math.sqrt(q1)
    return 2*root*q2, root*(1-2*q2)


def integration_times(time, exposure_seconds, subsamples=5):
    values = np.asarray(time,dtype=np.float64)
    exposure = np.broadcast_to(np.asarray(exposure_seconds,dtype=np.float64),values.shape)
    if values.ndim!=1 or not 0<len(values)<=1_000_000 or not np.isfinite(values).all():
        raise ValueError('Invalid or oversized transit times.')
    if not isinstance(subsamples,int) or not 1<=subsamples<=31:
        raise ValueError('Invalid exposure integration.')
    # Measurement fits rescale both time and exposure by a duration stretch.
    # The decoder separately enforces the real instrument cadence <= 3600 s.
    if not np.isfinite(exposure).all() or np.any(exposure<=0) or np.any(exposure>86400):
        raise ValueError('Invalid exposure durations.')
    offsets=(np.arange(subsamples,dtype=float)+.5)/subsamples-.5
    return np.ascontiguousarray((values[:,None]+exposure[:,None]*offsets/DAY).reshape(-1))


def validate_planet(planet):
    required=('period','epoch','a_rs','radius_ratio','impact','q1','q2','eccentricity','omega')
    if any(name not in planet or not math.isfinite(planet[name]) for name in required):
        raise ValueError('Planet geometry is incomplete.')
    if not (planet['period']>0 and planet['a_rs']>1 and 0<planet['radius_ratio']<1
            and 0<=planet['impact']<1+planet['radius_ratio']
            and 0<=planet['eccentricity']<.95):
        raise ValueError('Planet geometry is outside the model domain.')
    limb_darkening(planet['q1'],planet['q2'])


def planet_flux(time, planet, exposure_seconds, *, subsamples=5):
    validate_planet(planet)
    times=integration_times(time,exposure_seconds,subsamples)
    x,y,z=orbit_xy(times,planet['period'],planet['epoch'],planet['a_rs'],planet['impact'],
                   planet['eccentricity'],planet['omega'])
    u1,u2=limb_darkening(planet['q1'],planet['q2'])
    flux=occult(np.where(z>0,np.sqrt(x*x+y*y),1e8),planet['radius_ratio'],u1,u2)
    result=flux.reshape(-1,subsamples).mean(axis=1)
    if not np.isfinite(result).all():
        raise ValueError('The transit geometry produced a nonfinite model.')
    return result


def moon_geometry(planet, moon):
    validate_planet(planet)
    if any(name not in planet or not math.isfinite(planet[name]) or planet[name]<=0
           for name in ('stellar_radius_m','planet_mass_kg')):
        raise ValueError('Physical moon fits require a stellar radius and planet mass prior.')
    required=('mass_ratio','radius_ratio','period','phase','inclination','node','eccentricity','omega')
    if any(name not in moon or not math.isfinite(moon[name]) for name in required):
        raise ValueError('Moon geometry is incomplete.')
    if not (0<moon['mass_ratio']<=.2 and 0<moon['radius_ratio']<planet['radius_ratio']
            and 0<moon['period']<planet['period'] and 0<=moon['eccentricity']<.8
            and 0<=moon['inclination']<=180):
        raise ValueError('Moon geometry is outside the model domain.')
    radius=planet['stellar_radius_m']
    mass=planet['planet_mass_kg']
    moon_mass=mass*moon['mass_ratio']
    moon_axis=(G*(mass+moon_mass)*(moon['period']*DAY/(2*np.pi))**2)**(1/3)
    star_mass=4*np.pi**2*(planet['a_rs']*radius)**3/(G*(planet['period']*DAY)**2)
    hill=planet['a_rs']*radius*(1-planet['eccentricity'])*(mass/(3*star_mass))**(1/3)
    rp,rm=planet['radius_ratio']*radius,moon['radius_ratio']*radius
    # Explicit fluid-satellite Roche assumption; inference records this prior.
    density_ratio=(mass/rp**3)/(moon_mass/rm**3)
    roche=2.44*rp*density_ratio**(1/3)
    pericentre=moon_axis*(1-moon['eccentricity'])
    apocentre=moon_axis*(1+moon['eccentricity'])
    if pericentre<=max(rp+rm,roche) or apocentre>=hill:
        raise ValueError('Moon orbit violates the collision, fluid Roche or instantaneous Hill prior.')
    return {'axis_stellar_radii':moon_axis/radius,'hill_fraction':moon_axis/hill,
            'roche_stellar_radii':roche/radius,'moon_mass_kg':moon_mass,
            'derived_stellar_mass_kg':star_mass,
            'stability':'Roche/Hill admissibility only; long-term dynamics not established'}


def moon_flux(time, planet, moon, exposure_seconds, *, subsamples=5):
    geometry=moon_geometry(planet,moon)
    times=integration_times(time,exposure_seconds,subsamples)
    u1,u2=limb_darkening(planet['q1'],planet['q2'])
    xb,yb,zb=orbit_xy(times,planet['period'],planet['epoch'],planet['a_rs'],planet['impact'],
                       planet['eccentricity'],planet['omega'])
    dx,dy,dz=satellite_xyz(times,moon['period'],moon['phase'],geometry['axis_stellar_radii'],
                          moon['eccentricity'],moon['inclination'],moon['node'],moon['omega'])
    ratio=moon['mass_ratio']/(1+moon['mass_ratio'])
    xp,yp,zp=xb-ratio*dx,yb-ratio*dy,zb-ratio*dz
    xm,ym,zm=xb+(1-ratio)*dx,yb+(1-ratio)*dy,zb+(1-ratio)*dz
    # Exact upstream occultation bodies, without the small-radius interpolation
    # cache. Both hypotheses share geometry and exposure integration.
    planet_part=occult(np.where(zp>0,np.sqrt(xp*xp+yp*yp),1e8),planet['radius_ratio'],u1,u2)
    moon_part=occult(np.where(zm>0,np.sqrt(xm*xm+ym*ym),1e8),moon['radius_ratio'],u1,u2)
    moon_part=eclipse(xp,yp,xm,ym,planet['radius_ratio'],moon['radius_ratio'],moon_part,75)
    flux=(planet_part+moon_part-1).reshape(-1,subsamples).mean(axis=1)
    if not np.isfinite(flux).all():
        raise ValueError('The moon geometry produced a nonfinite model.')
    return flux
