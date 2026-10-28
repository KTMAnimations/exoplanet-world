"""Shared exact Keplerian sky coordinates for short- and long-period targets.

Pandora's straight transit-chord approximation is useful for long-period planets
but leaves measurable residuals for close-in giants. Use the full projected
orbit for both planet-only and planet–moon hypotheses so that this approximation
cannot become an apparent moon signal.
"""
import numpy as np
from .acceleration import jit


@jit(cache=True,nopython=True)
def eccentric_anomaly(mean,eccentricity):
    reduced=(mean+np.pi)%(2*np.pi)-np.pi
    value=reduced+0.85*eccentricity*np.sign(np.sin(reduced))
    for _ in range(48):
        step=(value-eccentricity*np.sin(value)-reduced)/(1-eccentricity*np.cos(value))
        value=value-step
        if np.max(np.abs(step))<1e-13:
            return value
    raise ValueError('Kepler equation did not converge.')


@jit(cache=True,nopython=True)
def orbit_xy(time,period,epoch,a_rs,impact,eccentricity,omega):
    angle=omega*np.pi/180
    conjunction=np.pi/2-angle
    eccentric0=2*np.arctan2(np.sqrt(1-eccentricity)*np.sin(conjunction/2),
                           np.sqrt(1+eccentricity)*np.cos(conjunction/2))
    mean0=eccentric0-eccentricity*np.sin(eccentric0)
    mean=mean0+2*np.pi*(time-epoch)/period
    eccentric=eccentric_anomaly(mean,eccentricity)
    denominator=1-eccentricity*np.cos(eccentric)
    cosf=(np.cos(eccentric)-eccentricity)/denominator
    sinf=np.sqrt(1-eccentricity**2)*np.sin(eccentric)/denominator
    cosangle=cosf*np.cos(angle)-sinf*np.sin(angle)
    sinangle=sinf*np.cos(angle)+cosf*np.sin(angle)
    cosine_inclination=impact/a_rs*(1+eccentricity*np.sin(angle))/(1-eccentricity**2)
    if abs(cosine_inclination)>1:
        raise ValueError('Inconsistent orbital inclination.')
    radius=a_rs*denominator
    return (-radius*cosangle,radius*sinangle*cosine_inclination,
            radius*sinangle*np.sqrt(1-cosine_inclination**2))


@jit(cache=True,nopython=True)
def satellite_xyz(time,period,phase,a_rs,eccentricity,inclination,node,omega):
    """Phase is mean longitude at BTJD zero, in cycles, for every eccentricity."""
    w=omega*np.pi/180
    O=node*np.pi/180
    i=inclination*np.pi/180
    mean=2*np.pi*(time/period-phase)-w
    eccentric=eccentric_anomaly(mean,eccentricity)
    denominator=1-eccentricity*np.cos(eccentric)
    cosf=(np.cos(eccentric)-eccentricity)/denominator
    sinf=np.sqrt(1-eccentricity**2)*np.sin(eccentric)/denominator
    cosangle=cosf*np.cos(w)-sinf*np.sin(w)
    sinangle=sinf*np.cos(w)+cosf*np.sin(w)
    radius=a_rs*denominator
    return (radius*(np.cos(O)*cosangle-np.sin(O)*sinangle*np.cos(i)),
            radius*(np.sin(O)*cosangle+np.cos(O)*sinangle*np.cos(i)),
            radius*sinangle*np.sin(i))
