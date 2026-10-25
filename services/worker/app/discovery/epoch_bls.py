"""Additive epoch-constrained BLS proposals using the pinned native arithmetic.

The unrestricted periodograms remain authoritative retained evidence. This
experiment also searches boxes near a *measured* event epoch, so a stronger dip
at an unrelated phase cannot remove that event from the follow-up proposals.
Every proposal still needs its own unchanged native flux checks.
"""
from functools import lru_cache
import ctypes
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

import numpy as np
from astropy.timeseries import BoxLeastSquares

from . import bls

VERSION = 'measured-epoch-bls-1'


def source():
    """Keep the original licensed kernel, adding only a phase admission test."""
    code = bls.C_SOURCE
    changes = [
        ('int run_bls (', 'int run_epoch_bls ('),
        ('    // Outputs\n',
         '    int n_anchors, double* anchors, double half_window,\n\n    // Outputs\n'),
        ('        double period = periods[p];', '''        double period = periods[p];
        double anchor_phases[5];
        for (int a = 0; a < n_anchors; ++a)
            anchor_phases[a] = wrap_into(anchors[a], period);'''),
        ('                // Estimate the in-transit and out-of-transit flux', '''                // Compare the exact returned box-center phase with measured
                // event phases. A full half-period window admits every box.
                if (half_window < 0.5 * period) {
                    double mid = wrap_into(n*bin_duration + 0.5*dur*bin_duration + min_t, period);
                    int allowed = 0;
                    for (int a = 0; a < n_anchors; ++a) {
                        double distance = fabs(mid - anchor_phases[a]);
                        if (fmin(distance, period - distance) <= half_window) {
                            allowed = 1;
                            break;
                        }
                    }
                    if (!allowed) continue;
                }
                // Estimate the in-transit and out-of-transit flux'''),
    ]
    for original, replacement in changes:
        if code.count(original) != 1:
            raise RuntimeError('Pinned BLS source changed; epoch constraint requires review.')
        code = code.replace(original, replacement)
    return code


def _load(path):
    library = ctypes.CDLL(str(path))
    function = library.run_epoch_bls
    pointer = ctypes.POINTER(ctypes.c_double)
    function.argtypes = [ctypes.c_int, pointer, pointer, pointer, ctypes.c_int, pointer,
                        ctypes.c_int, pointer, ctypes.c_int, ctypes.c_int,
                        ctypes.c_int, pointer, ctypes.c_double] + [pointer] * 7
    function.restype = ctypes.c_int

    def run(t, y, ivar, periods, durations, oversample, likelihood, anchors, half_window):
        # Undefined boxes must not expose uninitialized buffers as evidence.
        outputs = [np.full_like(periods, np.nan) for _ in range(7)]
        ptr = lambda a: a.ctypes.data_as(pointer)
        status = function(len(t), ptr(t), ptr(y), ptr(ivar), len(periods), ptr(periods),
            len(durations), ptr(durations), oversample, likelihood, len(anchors),
            ptr(anchors), half_window, *map(ptr, outputs))
        if status < 0:
            raise MemoryError('Epoch BLS workspace allocation failed.')
        if status:
            raise ValueError('Invalid epoch BLS periods or durations.')
        return tuple(outputs)
    return run


@lru_cache(maxsize=1)
def kernel():
    """Refuse unsupported arithmetic rather than change the declared search."""
    if not bls.UPSTREAM_MATCHES or sys.platform not in {'darwin', 'linux'}:
        raise RuntimeError('Epoch BLS requires the pinned Astropy native kernel.')
    compiler = shutil.which('cc')
    if compiler is None:
        raise RuntimeError('Epoch BLS compiler unavailable; follow-up is unresolved.')
    options = ['-O3', '-fno-math-errno', '-shared', '-fPIC']
    if sys.platform == 'darwin':
        if subprocess.run(['/usr/bin/xcode-select', '-p'], capture_output=True, timeout=3).returncode:
            raise RuntimeError('Epoch BLS requires installed developer tools.')
        options += ['-arch', platform.machine()]
        if platform.machine() == 'arm64':
            options += ['-mcpu=apple-m1']
    from .archive import root
    from .network import file_lock
    cache = root() / 'cache' / 'epoch-bls-native'
    cache.mkdir(parents=True, exist_ok=True)
    code = source()
    for contraction in ('fast', 'off'):
        flags = [*options, '-ffp-contract=' + contraction]
        digest = hashlib.sha256((code + repr(flags) + sys.platform + platform.machine()).encode()).hexdigest()
        destination = cache / (digest + '.so')
        with file_lock('epoch-bls-native:' + digest, timeout=45):
            if not destination.exists():
                with tempfile.TemporaryDirectory(dir=cache) as folder:
                    c_file, output = Path(folder) / 'epoch.c', Path(folder) / 'epoch.so'
                    c_file.write_text(code)
                    subprocess.run([compiler, *flags, str(c_file), '-lm', '-o', str(output)],
                                   check=True, capture_output=True, timeout=30)
                    os.replace(output, destination)
        run = _load(destination)
        # With an unrestricted window, all output arithmetic and tie order must
        # exactly match the installed native wheel on this host.
        if bls._verify(lambda *args: run(*args, np.array([0.]), float(max(args[3])))):
            return run
    raise RuntimeError('Epoch BLS failed native parity; follow-up is unresolved.')


def power(t, f, e, periods, durations, anchors, half_window, *, oversample=20):
    """Numeric-day likelihood periodogram, restricted to declared event phases."""
    arrays = [np.ascontiguousarray(a, dtype=np.float64) for a in (t, f, e, periods, durations, anchors)]
    t, f, e, periods, durations, anchors = arrays
    if any(a.ndim != 1 or not len(a) or not np.all(np.isfinite(a)) for a in arrays):
        raise ValueError('Epoch BLS requires nonempty finite one-dimensional arrays.')
    if (len(t) != len(f) or len(t) != len(e) or np.any(np.diff(t) < 0)
            or np.any(e <= 0) or np.min(periods) <= 0 or np.min(durations) < 1e-6
            or np.max(durations) >= np.min(periods) or len(anchors) > 5
            or not np.isfinite(half_window) or half_window <= 0
            or type(oversample) is not int or not 1 <= oversample <= 100
            or np.max(periods) / (np.min(durations) / oversample) > 1e6
            or np.ptp(t) / np.min(periods) > 1e9):
        raise ValueError('Invalid or unsupported epoch BLS coverage.')
    ivar = 1 / e**2
    if not np.all(np.isfinite(ivar)) or np.any(ivar <= 0):
        raise ValueError('Invalid epoch BLS weights.')
    t_ref = float(t[0])
    result = kernel()(t - t_ref, f - np.median(f), ivar, periods, durations,
                      oversample, True, anchors - t_ref, half_window)
    if np.any(np.isnan(result[0])) or np.any(np.isposinf(result[0])):
        raise ValueError('Epoch BLS has non-finite evidence.')
    return BoxLeastSquares(t, f, e)._format_results(t_ref, 'likelihood', periods, result)
