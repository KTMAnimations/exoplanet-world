"""Run the same Pandora bodies in native Python and Pyodide.

JIT is an optional acceleration, never an alternate model. Do not import Numba
in a WebAssembly interpreter. Native compilation disables upstream fast-math so
compiler reassociation is not a required part of the scientific specification.
"""
import os
import sys

if sys.platform != 'emscripten' and os.environ.get('EXOPLANET_WORLD_MOONS_PORTABLE') != '1':
    try:
        from numba import jit as _jit
    except ImportError:
        _jit = None
else:
    _jit = None

ENGINE = 'native-numba' if _jit else 'portable-numpy'


def jit(*args, **kwargs):
    if _jit:
        return _jit(*args, **{**kwargs,'fastmath':False})
    if args and callable(args[0]):
        return args[0]
    return lambda function:function
