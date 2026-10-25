"""Single-event proposal folding; exact joint scores rescore the proposals."""

import numpy as np
from numba import njit


@njit(cache=True)
def fold_periods(periods, qs, ds, epoch_step, durations):
    n = qs.shape[1]
    last = (n - 1) * epoch_step
    snrs = np.zeros(len(periods))
    pars = np.zeros((len(periods), 3))
    for i in range(len(periods)):
        period = periods[i]
        phases = int(np.ceil(period / epoch_step))
        step = period / phases
        best = -1.0
        for j in range(phases):
            epoch = j * step
            for d in range(len(durations)):
                if durations[d] >= period * 0.35:
                    continue
                num = 0.0
                den = 0.0
                count = 0
                t = epoch
                while t <= last:
                    index = int(t / epoch_step + 0.5)
                    if index < n and ds[d, index] > 0:
                        num += qs[d, index]
                        den += ds[d, index]
                        count += 1
                    t += period
                if den > 0 and num > 0 and count >= 2:
                    snr = num / np.sqrt(den)
                    if snr > best:
                        best = snr
                        pars[i, 0] = epoch
                        pars[i, 1] = durations[d]
                        pars[i, 2] = count
        snrs[i] = max(0.0, best)
    return snrs, pars
