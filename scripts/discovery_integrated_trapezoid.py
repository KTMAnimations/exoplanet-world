"""Offline exact boxcar integration of LEO's periodic trapezoid model."""
import numpy as np


def integrated(params, times, exposure_days):
    period, epoch = params['per'].value, params['epo'].value
    half = params['qtran'].value / 2
    flat = half * (1 - 2 * params['qin'].value)
    width = half - flat
    phase = (np.asarray(times) - epoch) / period
    phase -= np.floor(phase + .5)
    exposure = exposure_days / period
    if not 0 < exposure < 1 or not 0 <= flat <= half <= .5:
        raise ValueError('Invalid exposure or trapezoid domain')

    def primitive(x):
        cycle = np.floor(x + .5)
        local = x - cycle
        distance = abs(local)
        if width == 0:
            area = np.minimum(distance, half)
        else:
            ramp = np.clip(distance - flat, 0, width)
            area = np.minimum(distance, flat) + ramp * (1 - ramp / (2 * width))
        return cycle * (half + flat) + np.sign(local) * area

    average = (primitive(phase + exposure / 2) - primitive(phase - exposure / 2)) / exposure
    return params['zpt'].value - params['dep'].value * average
