"""Exact sorted-time BLS acceleration, with the pinned Astropy path as fallback.

The optional kernel reuses floor(time / period) between cycle boundaries and
avoids square roots for scores conservatively below the current winner. Boundary
and near-tie guards execute the original arithmetic. Bins, accumulation order,
winning objectives and tie rules remain Astropy's. Embedded C and its BSD license
travel in scientific exports.
"""
from functools import lru_cache
import hashlib
import inspect
from pathlib import Path
import sys

import numpy as np
from astropy.timeseries import BoxLeastSquares as AstropyBLS
from astropy.timeseries.periodograms.bls import methods

POWER_SHA = '20a78a9dfdfc672628dc5ae65cd74f8cf98a643a45978a3e8ae5af83d25572e4'
KERNEL_SHA = '6458ffbcde80439da9cc7a225a682b48d7e93fcf3dbc6c1ff5f8bbf4d3e3db33'
try:
    UPSTREAM_MATCHES = (hashlib.sha256(inspect.getsource(AstropyBLS.power).encode()).hexdigest() == POWER_SHA
        and hashlib.sha256(Path(methods.__file__).with_name('bls.c').read_bytes()).hexdigest() == KERNEL_SHA)
except (OSError, TypeError):
    UPSTREAM_MATCHES = False


def _load(path):
    import ctypes
    library = ctypes.CDLL(str(path))
    function = library.run_bls
    pointer = ctypes.POINTER(ctypes.c_double)
    function.argtypes = [ctypes.c_int, pointer, pointer, pointer, ctypes.c_int, pointer,
                         ctypes.c_int, pointer, ctypes.c_int, ctypes.c_int] + [pointer] * 7
    function.restype = ctypes.c_int

    def run(t, y, ivar, periods, durations, oversample, likelihood):
        outputs = [np.empty_like(periods) for _ in range(7)]
        ptr = lambda array: array.ctypes.data_as(pointer)
        status = function(len(t), ptr(t), ptr(y), ptr(ivar), len(periods), ptr(periods),
                          len(durations), ptr(durations), oversample, likelihood, *map(ptr, outputs))
        if status < 0:
            raise MemoryError('BLS workspace allocation failed')
        if status:
            raise ValueError('Invalid BLS periods or durations')
        return tuple(outputs)
    return run


def _verify(run):
    """Gate each compiled kernel against the installed wheel's rounding rules."""
    rng = np.random.default_rng(8339)
    t = np.sort(np.concatenate((rng.uniform(0, 120, 1500), np.arange(300)*.5)))
    y, ivar = rng.normal(0, .01, len(t)), rng.uniform(10, 1000, len(t))
    periods = np.ascontiguousarray(np.r_[rng.uniform(.5, 20, 137), .5, 1., 2., 16.])
    for oversample in (10, 20):
        for objective in (False, True):
            arguments = (t, y, ivar, periods, np.array([.02, .04, .125]), oversample, objective)
            expected, actual = methods.bls_fast(*arguments), run(*arguments)
            if not all(np.array_equal(a, b, equal_nan=True) for a, b in zip(expected, actual)):
                return False
    return True


@lru_cache(maxsize=1)
def kernel():
    if not UPSTREAM_MATCHES or sys.platform not in {'darwin', 'linux'}:
        return None
    import logging
    import os
    import platform
    import shutil
    import subprocess
    import tempfile
    from .archive import root
    from .network import file_lock
    compiler = shutil.which('cc')
    if compiler is None:
        return None
    flags = ['-O3', '-fno-math-errno', '-shared', '-fPIC']
    if sys.platform == 'darwin':
        # /usr/bin/cc can otherwise open an interactive developer-tools installer.
        try:
            if subprocess.run(['/usr/bin/xcode-select', '-p'], capture_output=True, timeout=3).returncode:
                return None
        except (OSError, subprocess.SubprocessError):
            return None
        flags += ['-arch', platform.machine()]
        if platform.machine() == 'arm64':
            flags += ['-mcpu=apple-m1']
    try:
        cache = root() / 'cache' / 'bls-native'
        cache.mkdir(parents=True, exist_ok=True)
        # Wheels can use different FP contraction settings. Accept a build only
        # when every parity probe matches this host's installed upstream kernel.
        for contraction in ('fast', 'off'):
            options = [*flags, '-ffp-contract=' + contraction]
            identity = hashlib.sha256((C_SOURCE + repr(options) + platform.machine() + sys.platform).encode()).hexdigest()
            destination = cache / (identity + '.so')
            with file_lock('bls-native:' + identity, timeout=45):
                if not destination.is_file():
                    with tempfile.TemporaryDirectory(dir=cache) as folder:
                        source = Path(folder) / 'bls.c'
                        source.write_text(C_SOURCE)
                        output = Path(folder) / 'bls.so'
                        subprocess.run([compiler, *options, str(source), '-lm', '-o', str(output)],
                                       check=True, capture_output=True, timeout=30)
                        os.replace(output, destination)
                run = _load(destination)
                if _verify(run):
                    return run
    except (OSError, ValueError, subprocess.SubprocessError):
        logging.warning('Native BLS unavailable; retaining the Astropy search', exc_info=True)
    return None


class BoxLeastSquares(AstropyBLS):
    execution = 'Astropy upstream'

    def power(self, period, duration, objective=None, method=None, oversample=10):
        self.execution = 'Astropy upstream'
        # Keep Astropy's general API for units, absolute times, exotic objectives,
        # unsupported inputs and machines without a validated native compiler.
        if (not UPSTREAM_MATCHES or objective not in ('snr', 'likelihood') or method not in (None, 'fast')
                or type(self._trel) is not np.ndarray or type(self.y) is not np.ndarray
                or type(self.dy) is not np.ndarray or type(oversample) is not int or not 1 <= oversample <= 100):
            return super().power(period, duration, objective, method, oversample)
        period, duration = self._validate_period_and_duration(period, duration)
        arrays = (self._trel, self.y, self.dy, period, duration)
        if (any(type(a) is not np.ndarray or a.ndim != 1 or not len(a) or not np.isfinite(a).all() for a in arrays)
                or np.any(self.dy <= 0) or np.any(np.diff(self._trel) < 0)
                or min(duration) < 1e-6 or max(period) / (min(duration)/oversample) > 1e6
                or min(period) <= 0 or np.ptp(self._trel)/min(period) > 1e9):
            return super().power(period, duration, objective, method, oversample)
        run = kernel()
        if run is None:
            return super().power(period, duration, objective, method, oversample)
        t = np.ascontiguousarray(self._trel, dtype=np.float64)
        t_ref = np.min(t)
        y = np.ascontiguousarray(self.y, dtype=np.float64)
        ivar = 1.0 / np.ascontiguousarray(self.dy, dtype=np.float64)**2
        if not np.isfinite(ivar).all() or np.any(ivar <= 0):
            return super().power(period, duration, objective, method, oversample)
        arguments = (t-t_ref, y-np.median(y), ivar, np.ascontiguousarray(period, dtype=np.float64),
                     np.ascontiguousarray(duration, dtype=np.float64), oversample, objective == 'likelihood')
        from .bls_metal import try_run
        output = try_run(*arguments)
        gpu_used = output is not None
        if output is None:
            output = run(*arguments)
        if not np.isfinite(output[0]).all():
            # Astropy leaves other output buffers undefined when no box has
            # usable in/out-of-transit weight. Preserve that upstream path.
            return super().power(period, duration, objective, method, oversample)
        self.execution = 'metal-exact-binary64-v1' if gpu_used else 'exact-sorted-cycle-reuse-v1'
        return self._format_results(t_ref, objective, period, output)


C_SOURCE = r'''
/*
Copyright (c) 2011-2024, Astropy Developers

All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this
  list of conditions and the following disclaimer.
* Redistributions in binary form must reproduce the above copyright notice, this
  list of conditions and the following disclaimer in the documentation and/or
  other materials provided with the distribution.
* Neither the name of the Astropy Team nor the names of its contributors may be
  used to endorse or promote products derived from this software without
  specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON
ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

Modified by exoplanet.world contributors, 2026-10-23.
Changes: inline objective; reuse sorted-time cycle indices with exact division
near boundaries; skip square roots only for conservatively subwinning scores.
No changes to accumulation, templates, winning scores or tie order.
*/
/* Licensed under a 3-clause BSD style license - see LICENSE.rst */

#include <math.h>
#include <float.h>
#include <stdlib.h>

#if defined(_OPENMP)
#include <omp.h>
#endif

#ifndef INFINITY
#define INFINITY (1.0 / 0.0)
#endif

static inline void compute_objective(
    double y_in,
    double y_out,
    double ivar_in,
    double ivar_out,
    int obj_flag,
    double* objective,
    double* log_likelihood,
    double* depth,
    double* depth_err,
    double* depth_snr
) {
    if (obj_flag) {
        double arg = y_out - y_in;
        *log_likelihood = 0.5*ivar_in*arg*arg;
        *objective = *log_likelihood;
    } else {
        *depth = y_out - y_in;
        *depth_err = sqrt(1.0 / ivar_in + 1.0 / ivar_out);
        *depth_snr = *depth / *depth_err;
        *objective = *depth_snr;
    }
}

static inline double wrap_into (double x, double period)
{
    return x - period * floor(x / period);
}

int run_bls (
    // Inputs
    int N,                   // Length of the time array
    double* t,               // The list of timestamps
    double* y,               // The y measured at ``t``
    double* ivar,            // The inverse variance of the y array

    int n_periods,
    double* periods,         // The period to test in units of ``t``

    int n_durations,         // Length of the durations array
    double* durations,       // The durations to test in units of ``bin_duration``
    int oversample,          // The number of ``bin_duration`` bins in the maximum duration

    int obj_flag,            // A flag indicating the periodogram type
                             // 0 - depth signal-to-noise
                             // 1 - log likelihood

    // Outputs
    double* best_objective,  // The value of the periodogram at maximum
    double* best_depth,      // The estimated depth at maximum
    double* best_depth_err,  // The uncertainty on ``best_depth``
    double* best_duration,   // The best fitting duration in units of ``t``
    double* best_phase,      // The phase of the mid-transit time in units of
                             // ``t``
    double* best_depth_snr,  // The signal-to-noise ratio of the depth estimate
    double* best_log_like    // The log likelihood at maximum
) {
    // Start by finding the period and duration ranges
    double max_period = periods[0], min_period = periods[0];
    int k;
    for (k = 1; k < n_periods; ++k) {
        if (periods[k] < min_period) min_period = periods[k];
        if (periods[k] > max_period) max_period = periods[k];
    }
    if (min_period < DBL_EPSILON) return 1;
    double min_duration = durations[0], max_duration = durations[0];
    for (k = 1; k < n_durations; ++k) {
        if (durations[k] < min_duration) min_duration = durations[k];
        if (durations[k] > max_duration) max_duration = durations[k];
    }
    if ((max_duration > min_period) || (min_duration < DBL_EPSILON)) return 2;

    // Compute the durations in terms of bin_duration
    double bin_duration = min_duration / ((double)oversample);
    int max_n_bins = (int)(ceil(max_period / bin_duration)) + oversample;

    int nthreads, blocksize = max_n_bins+1;
#if defined(_OPENMP)
#pragma omp parallel
{
    nthreads = omp_get_num_threads();
}
#else
    nthreads = 1;
#endif

    // Allocate the work arrays
    double* mean_y_0 = (double*)malloc(nthreads*blocksize*sizeof(double));
    if (mean_y_0 == NULL) {
        return -2;
    }
    double* mean_ivar_0 = (double*)malloc(nthreads*blocksize*sizeof(double));
    if (mean_ivar_0 == NULL) {
        free(mean_y_0);
        return -3;
    }

    // Pre-accumulate some factors.
    double min_t = INFINITY;
    double sum_y = 0.0, sum_ivar = 0.0;
    int i;
#if defined(_OPENMP)
    #pragma omp parallel for reduction(+:sum_y), reduction(+:sum_ivar)
#endif
    for (i = 0; i < N; ++i) {
        min_t = fmin(min_t, t[i]);
        sum_y += y[i] * ivar[i];
        sum_ivar += ivar[i];
    }

    // Loop over periods and do the search
    int p;
#if defined(_OPENMP)
    #pragma omp parallel for
#endif
    for (p = 0; p < n_periods; ++p) {
#if defined(_OPENMP)
        int ithread = omp_get_thread_num();
#else
        int ithread = 0;
#endif
        int block = blocksize * ithread;
        double period = periods[p];
        int n_bins = (int)(ceil(period / bin_duration)) + oversample;

        double* mean_y = mean_y_0 + block;
        double* mean_ivar = mean_ivar_0 + block;

        // This first pass bins the data into a fine-grain grid in phase from zero
        // to period and computes the weighted sum and inverse variance for each
        // bin.
        int n, ind;
        for (n = 0; n < n_bins+1; ++n) {
            mean_y[n] = 0.0;
            mean_ivar[n] = 0.0;
        }
        double epoch = 0.0, edge = 0.0;
        for (n = 0; n < N; ++n) {
            double x = t[n] - min_t;
            if (x >= edge) {
                epoch = floor(x / period);
                double next = period * (epoch + 1.0);
                edge = next - 8.0 * DBL_EPSILON * fmax(1.0, fabs(next));
            }
            int ind = (int)((x - period * epoch) / bin_duration) + 1;
            mean_y[ind] += y[n] * ivar[n];
            mean_ivar[ind] += ivar[n];
        }

        // To simplify calculations below, we wrap the binned values around and pad
        // the end of the array with the first ``oversample`` samples.
        for (n = 1, ind = n_bins - oversample; n <= oversample; ++n, ++ind) {
            mean_y[ind] = mean_y[n];
            mean_ivar[ind] = mean_ivar[n];
        }

        // To compute the estimates of the in-transit flux, we need the sum of
        // mean_y and mean_ivar over a given set of transit points. To get this
        // fast, we can compute the cumulative sum and then use differences between
        // points separated by ``duration`` bins. Here we convert the mean arrays
        // to cumulative sums.
        for (n = 1; n <= n_bins; ++n) {
            mean_y[n] += mean_y[n-1];
            mean_ivar[n] += mean_ivar[n-1];
        }

        // Then we loop over phases (in steps of n_bin) and durations and find the
        // best fit value. By looping over durations here, we get to reuse a lot of
        // the computations that we did above.
        double objective, log_like, depth, depth_err, depth_snr;
        best_objective[p] = -INFINITY;
        int k;
        for (k = 0; k < n_durations; ++k) {
            int dur = (int)(round(durations[k] / bin_duration));
            int n_max = n_bins-dur;
            for (n = 0; n <= n_max; ++n) {
                // Estimate the in-transit and out-of-transit flux
                double y_in = mean_y[n+dur] - mean_y[n];
                double ivar_in = mean_ivar[n+dur] - mean_ivar[n];
                double y_out = sum_y - y_in;
                double ivar_out = sum_ivar - ivar_in;

                // Skip this model if there are no points in transit
                if ((ivar_in < DBL_EPSILON) || (ivar_out < DBL_EPSILON)) {
                    continue;
                }

                // Normalize to compute the actual value of the flux
                y_in /= ivar_in;
                y_out /= ivar_out;

                // Near ties and underflow/overflow always use the original
                // objective. For normal finite squares, sixteen epsilons cover
                // the rounding in both products, sqrt and division. Only a
                // strictly subwinning score can bypass the expensive sqrt.
                if (y_out < y_in) continue;
                if (!obj_flag && best_objective[p] > 0.0) {
                    double dep = y_out - y_in;
                    double variance = 1.0/ivar_in + 1.0/ivar_out;
                    double lhs = dep*dep;
                    double rhs = (best_objective[p]*best_objective[p])*variance;
                    if (isfinite(lhs) && isfinite(rhs) && lhs > DBL_MIN && rhs > DBL_MIN
                        && lhs < rhs*(1.0-16.0*DBL_EPSILON)) continue;
                }
                // Either compute the log likelihood or the signal-to-noise
                // ratio
                compute_objective(y_in, y_out, ivar_in, ivar_out, obj_flag,
                        &objective, &log_like, &depth, &depth_err, &depth_snr);

                // If this is the best result seen so far, keep it
                if (y_out >= y_in && objective > best_objective[p]) {
                    best_objective[p] = objective;

                    // Compute the other parameters
                    compute_objective(y_in, y_out, ivar_in, ivar_out, (obj_flag == 0),
                            &objective, &log_like, &depth, &depth_err, &depth_snr);

                    best_depth[p]     = depth;
                    best_depth_err[p] = depth_err;
                    best_depth_snr[p] = depth_snr;
                    best_log_like[p]  = log_like;
                    best_duration[p]  = dur * bin_duration;
                    best_phase[p]     = fmod(n*bin_duration + 0.5*best_duration[p] + min_t, period);
                }
            }
        }
    }

    // Clean up
    free(mean_y_0);
    free(mean_ivar_0);

    return 0;
}
'''
