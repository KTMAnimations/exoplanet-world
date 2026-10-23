"""Skip a discarded statistic only in the exact pinned aperture implementation."""
import ast
import hashlib
import inspect
import sys

import numpy as np


_BODIES = {
    'aperPhot': '6a735264aa335b7283ee82d5a729a6335b2c4a6b84350eb23d267250e8b55112',
    'skybg_phot': '2783751ac735849e6261a30a0eb68ea47724f119877d2c6d4f8f01ff637ae797',
}
_ERRORS = {'divide': 'warn', 'over': 'warn', 'under': 'ignore', 'invalid': 'warn'}


def discards_scatter(aperture, background):
    # These pinned bodies assign sigmabg and Nbg without ever reading them.
    # Source changes (including beginning to use those values) fail closed.
    try:
        for name, function in (('aperPhot', aperture), ('skybg_phot', background)):
            if function.__globals__.get('np') is not np:
                return False
            tree = ast.parse(inspect.getsource(function))
            # Python 3.12 adds empty type-parameter fields to ordinary function
            # nodes. They do not change these bodies; real generics fail closed.
            for node in ast.walk(tree):
                if getattr(node, 'type_params', None) == []:
                    del node.type_params
            if hashlib.sha256(ast.dump(tree, include_attributes=False).encode()).hexdigest() != _BODIES[name]:
                return False
        return True
    except (OSError, TypeError, SyntaxError):
        return False


class UnusedScatter:
    def __init__(self, owner):
        self.owner = owner
        self.safe_source = False

    def prepare(self, data):
        self.safe_source = False
        if (type(data) is not np.ndarray or data.dtype.kind != 'f' or data.dtype.itemsize != 8
                or not data.flags.c_contiguous):
            return
        # A private immutable frame bounds every clipped background subset.
        # Inspect IEEE bits so this precheck cannot emit floating-point warnings
        # for NaNs/infinities outside the measured apertures. Allow NaNs; reject
        # infinities and finite magnitudes above 2**64. This conservative bound
        # keeps sums and squared deviations far below float64 overflow.
        bits = data.view(np.dtype('u8').newbyteorder(data.dtype.byteorder)).reshape(-1)
        # At most 1 MiB of magnitudes plus two boolean masks, even for 16 MP
        # images. The bounds check must not add another full-image working set.
        for start in range(0, bits.size, 128 * 1024):
            magnitude = bits[start:start + 128 * 1024] & np.uint64(0x7fffffffffffffff)
            if np.any((magnitude > np.uint64(0x43f0000000000000))
                      & (magnitude <= np.uint64(0x7ff0000000000000))):
                return
        self.safe_source = True

    def __call__(self, values, *args, **kwargs):
        if (self.owner.active and self.safe_source
                and sys._getframe(1).f_code is self.owner.original.__code__
                and not args and not kwargs and type(values) is np.ndarray
                and values.ndim == 1 and values.dtype == np.dtype('float64')
                and np.geterr() == _ERRORS and np.isfinite(values).any()):
            # The verified aperPhot body discards this slot. No returned flux or
            # background is changed. Empty/all-NaN subsets, extreme inputs and
            # custom numerical policies keep the original warning/error behavior.
            return 0.
        return np.nanstd(values, *args, **kwargs)
