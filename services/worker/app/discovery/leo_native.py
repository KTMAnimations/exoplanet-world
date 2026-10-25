# SPDX-License-Identifier: GPL-3.0-or-later
"""Qualified native execution of LEO's existing SES/MES window arithmetic.

Keep NumPy's pairwise reduction order, chronological selections and rounding.
The installed NumPy build and the complete window calculation are qualified
before use; unsupported runtimes retain the Python implementation in leo_ses.
The GPL text is included in leo_ses.py and scientific source exports.
"""
from functools import lru_cache
import hashlib
import logging
from pathlib import Path
import sys

import numpy as np


def _load(path):
    import ctypes
    lib = ctypes.CDLL(str(path))
    double = ctypes.POINTER(ctypes.c_double)
    integer = ctypes.POINTER(ctypes.c_int64)
    function = lib.leo_windows
    function.argtypes = [ctypes.c_int, double, double, double, integer] + [integer] * 9 + [ctypes.c_double] * 2 + [double] * 7
    function.restype = ctypes.c_int
    summation = lib.leo_sum
    summation.argtypes = [double, ctypes.c_int]
    summation.restype = ctypes.c_double

    def run(time, weights, weighted_flux, near, order, ranks, lefts, rights, phase_lefts,
            phase_rights, wrap_lefts, wrap_rights, wraps, period, zero):
        doubles = [np.ascontiguousarray(a, dtype=np.float64) for a in (time, weights, weighted_flux)]
        integers = [np.ascontiguousarray(a, dtype=np.int64) for a in
                    (near, order, ranks, lefts, rights, phase_lefts, phase_rights, wrap_lefts, wrap_rights, wraps)]
        outputs = [np.empty(len(time), dtype=np.float64) for _ in range(7)]
        ptr = lambda a, kind: a.ctypes.data_as(kind)
        status = function(len(time), *[ptr(a, double) for a in doubles], *[ptr(a, integer) for a in integers],
                          period, zero, *[ptr(a, double) for a in outputs])
        if status:
            return None
        # NumPy handles empty out-of-transit windows with its original error
        # policy. Preserve the original division and square-root operations.
        numerator, denominator = outputs[-2:]
        outputs[-2] = numerator / denominator
        outputs[-1] = 1 / np.sqrt(denominator)
        return outputs

    def total(values):
        return summation(values.ctypes.data_as(double), len(values))
    run.total = total
    return run


def _verify(run):
    """Check actual wheel reductions and every output of representative windows."""
    rng = np.random.default_rng(981733)
    for n in [0, *range(1, 140), 255, 256, 257, 1023, 4097, 8192]:
        for values in (rng.normal(size=n), rng.uniform(1e-10, 1e12, n)):
            if run.total(values) != values.sum():
                return False
    from leo_vetter.utils import phasefold
    for n, period, duration in [(73, .5, .24), (700, 3.2, .08), (900, 1., .5)]:
        time = np.sort(np.r_[rng.uniform(0, 30, n), np.arange(50) * .125])
        phase = phasefold(time, period, .125); phase[phase < 0] += 1
        half = duration / period / 2
        near = abs(phasefold(time, period, .125)) < duration / period
        weights = rng.uniform(1e3, 1e8, len(time))
        weighted_flux = weights * rng.normal(1, .001, len(time))
        order = np.argsort(phase); ranks = np.empty(len(time), dtype=np.int64); ranks[order] = np.arange(len(time))
        ordered = phase[order]
        lefts = np.searchsorted(time, time - duration / 2, side='left')
        rights = np.searchsorted(time, time + duration / 2, side='right')
        lo = np.searchsorted(ordered, phase - half, side='right')
        hi = np.searchsorted(ordered, phase + half, side='left')
        wl = np.searchsorted(ordered, phase - half + 1, side='left')
        wr = np.searchsorted(ordered, phase + half - 1, side='right')
        wraps = np.where(phase < half, 1, np.where(phase > 1 - half, 2, 0))
        expected = [np.zeros(len(time)) for _ in range(7)]
        with np.errstate(all='ignore'):
            for i in range(len(time)):
                indices = order[lo[i]:hi[i]]
                if wraps[i] == 1:
                    indices = np.r_[indices, order[wl[i]:]]
                elif wraps[i] == 2:
                    indices = np.r_[indices, order[:wr[i]]]
                indices = np.sort(indices)
                a, b = lefts[i], rights[i]
                expected[0][i] = 1 - weighted_flux[a:b].sum() / weights[a:b].sum()
                expected[1][i] = b - a
                expected[2][i] = 1 - weighted_flux[indices].sum() / weights[indices].sum()
                expected[3][i] = len(indices)
                epochs = np.round((time[indices] - time[i]) / period)
                expected[4][i] = int(len(epochs) > 0) + np.count_nonzero(np.diff(epochs))
                use = ~near[a:b]
                denominator = weights[a:b][use].sum()
                expected[5][i] = weighted_flux[a:b][use].sum() / denominator
                expected[6][i] = 1 / np.sqrt(denominator)
            actual = run(time, weights, weighted_flux, near, order, ranks, lefts, rights, lo, hi, wl, wr, wraps, period, 1.)
        if actual is None or not all(np.array_equal(a, b, equal_nan=True) for a, b in zip(expected, actual)):
            return False
    return True


@lru_cache(maxsize=1)
def kernel():
    if sys.platform not in {'darwin', 'linux'} or np.__version__ != '1.26.4':
        return None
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
    options = ['-O3', '-fno-math-errno', '-ffp-contract=off', '-shared', '-fPIC']
    if sys.platform == 'darwin':
        try:
            if subprocess.run(['/usr/bin/xcode-select', '-p'], capture_output=True, timeout=3).returncode:
                return None
        except (OSError, subprocess.SubprocessError):
            return None
        options += ['-arch', platform.machine()]
    identity = hashlib.sha256((C_SOURCE + repr(options) + platform.machine()).encode()).hexdigest()
    try:
        cache = root() / 'cache' / 'leo-native'; cache.mkdir(parents=True, exist_ok=True)
        destination = cache / (identity + '.so')
        with file_lock('leo-native:' + identity, timeout=45):
            if not destination.exists():
                with tempfile.TemporaryDirectory(dir=cache) as temporary:
                    source = Path(temporary) / 'leo.c'; source.write_text(C_SOURCE)
                    output = Path(temporary) / 'leo.so'
                    subprocess.run([compiler, *options, str(source), '-lm', '-o', str(output)],
                                   check=True, capture_output=True, timeout=30)
                    os.replace(output, destination)
            run = _load(destination)
            if _verify(run):
                return run
    except (OSError, ValueError, subprocess.SubprocessError):
        logging.warning('Native SES/MES unavailable; retaining exact NumPy windows', exc_info=True)
    return None


C_SOURCE = r'''
/* SPDX-License-Identifier: GPL-3.0-or-later
 * Independent executor for the existing LEO window calculations.
 * Reduction ordering matches NumPy 1.26.4's float64 pairwise algorithm:
 * numpy/core/src/umath/loops_utils.h.src (BSD-3-Clause).
 */
#include <stdint.h>
#include <stdlib.h>
#include <math.h>

static double pair(const double *x, int n) {
    if (n < 8) {
        double value = -0.0;
        for (int j=0; j<n; j++) value += x[j];
        return value;
    }
    if (n > 128) {
        int middle = (n / 2) & ~7;
        return pair(x, middle) + pair(x + middle, n - middle);
    }
    double accum[8];
    for (int k=0; k<8; k++) accum[k] = x[k];
    int j;
    for (j=8; j<n-n%8; j+=8)
        for (int k=0; k<8; k++) accum[k] += x[j+k];
    double value = ((accum[0]+accum[1])+(accum[2]+accum[3])) +
                   ((accum[4]+accum[5])+(accum[6]+accum[7]));
    for (; j<n; j++) value += x[j];
    return value;
}
double leo_sum(const double *x, int n) { return 0.0 + pair(x, n); }
static int compare(const void *left, const void *right) {
    int64_t a=*(const int64_t *)left, b=*(const int64_t *)right;
    return (a>b)-(a<b);
}
int leo_windows(int n, const double *time, const double *weights, const double *flux,
    const int64_t *near, const int64_t *order, const int64_t *ranks,
    const int64_t *left, const int64_t *right, const int64_t *lo, const int64_t *hi,
    const int64_t *wrap_left, const int64_t *wrap_right, const int64_t *wrap,
    double period, double zero, double *dep_ses, double *n_ses, double *dep_mes,
    double *n_mes, double *events, double *bin_flux, double *bin_weight) {
    double *w=malloc((size_t)n*sizeof(double)), *f=malloc((size_t)n*sizeof(double));
    int64_t *indices=malloc((size_t)n*sizeof(int64_t));
    int status=0;
    if (!w || !f || !indices) { status=1; goto done; }
    for (int i=0; i<n; i++) {
        int a=left[i], count=right[i]-a;
        if (count > 8192) { status=2; goto done; }
        n_ses[i]=count;
        dep_ses[i]=zero-(0.0+pair(flux+a,count))/(0.0+pair(weights+a,count));
        int size=hi[i]-lo[i];
        if (wrap[i]==1) size+=n-wrap_left[i];
        if (wrap[i]==2) size+=wrap_right[i];
        if (size > 8192) { status=2; goto done; }
        int used=0;
        if (size >= (n/32 > 256 ? n/32 : 256)) {
            for (int j=0; j<n; j++) {
                int selected=(ranks[j]>=lo[i] && ranks[j]<hi[i]);
                if (wrap[i]==1) selected|=ranks[j]>=wrap_left[i];
                if (wrap[i]==2) selected|=ranks[j]<wrap_right[i];
                if (selected) indices[used++]=j;
            }
        } else {
            for (int j=lo[i]; j<hi[i]; j++) indices[used++]=order[j];
            if (wrap[i]==1)
                for (int j=wrap_left[i]; j<n; j++) indices[used++]=order[j];
            if (wrap[i]==2)
                for (int j=0; j<wrap_right[i]; j++) indices[used++]=order[j];
            qsort(indices,(size_t)used,sizeof(int64_t),compare);
        }
        if (used != size || !used) { status=3; goto done; }
        double previous=0.; int number=0;
        for (int j=0; j<used; j++) {
            int index=indices[j]; w[j]=weights[index]; f[j]=flux[index];
            double epoch=nearbyint((time[index]-time[i])/period);
            if (!j || epoch!=previous) number++;
            previous=epoch;
        }
        events[i]=number; n_mes[i]=used;
        dep_mes[i]=zero-(0.0+pair(f,used))/(0.0+pair(w,used));
        used=0;
        for (int j=left[i]; j<right[i]; j++)
            if (!near[j]) { w[used]=weights[j]; f[used++]=flux[j]; }
        bin_flux[i]=0.0+pair(f,used); bin_weight[i]=0.0+pair(w,used);
    }
done:
    free(w); free(f); free(indices);
    return status;
}
'''
