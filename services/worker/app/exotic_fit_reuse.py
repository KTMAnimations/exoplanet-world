"""Reuse a preliminary fit when a later trial has byte-identical fit inputs.

EXOTIC 4.3.1 takes its sky value from the mode of a square box whose half-width
is the rounded aperture plus annulus radius. Neighbouring annuli that round to
the same box give every star the same flux series, so the aperture search
repeats the same fit. The outlier clip before each fit draws from NumPy's
global generator, so it always runs; this adapter starts after it and compares
the clipped arrays themselves. Two trials share a fit only when their times,
fluxes, uncertainties, airmasses, priors, bounds and numerical policies have
the same bytes. Never round a key.
"""
from collections import OrderedDict
import struct
import sys
import warnings

import numpy as np


_FLOAT64 = np.dtype("float64")
_INPUT, _ARRAY, _DICT, _VALUE = range(4)
_NUMBERS = (float, np.float64, int)
_PLAIN = (*_NUMBERS, str, bool, type(None))
_ERROR_MODES = {"ignore", "warn", "raise"}


def _series(value):
    # Fancy indexing in the pinned fit gives exactly this kind of array. Other
    # dtypes, layouts and subclasses can take different NumPy loops.
    return (type(value) is np.ndarray and value.ndim == 1 and value.dtype == _FLOAT64
            and value.flags.c_contiguous and value.flags.aligned)


def _number(value):
    kind = type(value)
    if kind is int:
        return kind, value
    if kind is float or kind is np.float64:
        return kind, struct.pack("=d", value)  # Keeps signed zero and every bit.
    raise TypeError(kind)


def _measurements(time, data, dataerr, airmass, jd_times, bounds):
    """The exact bytes of every argument the fit must leave unchanged."""
    arrays = (time, data, dataerr, airmass) if jd_times is None else (time, data, dataerr, airmass, jd_times)
    if type(bounds) is not dict or not all(_series(value) for value in arrays):
        raise TypeError("unrecognised fit input")
    limits = []
    for name, pair in bounds.items():
        if type(pair) not in (list, tuple):
            raise TypeError(type(pair))
        limits.append((name, type(pair), *(part for value in pair for part in _number(value))))
    return tuple(value.tobytes() for value in arrays), jd_times is None, tuple(limits)


class _Watched:
    """Pass every write through and remember that one happened."""

    def __init__(self, stream):
        self.stream, self.used = stream, False

    def write(self, text):
        self.used = True
        return self.stream.write(text)

    def __getattr__(self, name):
        return getattr(self.stream, name)


class ReusedFits:
    def __init__(self, original, *, max_entries=256, max_bytes=16 * 1024**2):
        self.original = original
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self.cache = OrderedDict()
        self.bytes = self.hits = self.misses = self.unkeyed = 0

    def key(self, time, data, dataerr, airmass, prior, bounds, *args, **kwargs):
        # Only the pinned candidate call is recognised: fit_lightcurve passes
        # exactly jd_times and mode='lm'. Everything else runs upstream.
        if (args or kwargs.keys() != {"jd_times", "mode"} or type(kwargs["mode"]) is not str
                or kwargs["mode"] != "lm" or type(prior) is not dict):
            return None
        inputs = (time, data, dataerr, airmass, prior, bounds, kwargs["jd_times"])
        if len({id(value) for value in inputs}) != len(inputs):
            return None  # One object in two roles could differ in a later call.
        errors = np.geterr()
        if not set(errors.values()) <= _ERROR_MODES:
            return None  # Callbacks and direct printing are side effects of the fit.
        try:
            return (*_measurements(time, data, dataerr, airmass, kwargs["jd_times"], bounds),
                    tuple((name, *_number(value)) for name, value in prior.items()),
                    tuple(errors.items()), tuple(warnings.filters))
        except TypeError:
            return None

    def __call__(self, time, data, dataerr, airmass, prior, bounds, *args, **kwargs):
        key = self.key(time, data, dataerr, airmass, prior, bounds, *args, **kwargs)
        if key is None:
            self.unkeyed += 1
            return self.original(time, data, dataerr, airmass, prior, bounds, *args, **kwargs)
        inputs = dict(time=time, data=data, dataerr=dataerr, airmass=airmass, prior=prior,
                      bounds=bounds, jd_times=kwargs["jd_times"])
        saved = self.cache.get(key)
        if saved is not None:
            self.hits += 1
            self.cache.move_to_end(key)
            fields, fitted_prior, _ = saved
            # The fit leaves its last evaluated parameters in the caller's prior.
            prior.update(fitted_prior)
            result = self.original.__new__(self.original)
            state = vars(result)
            for name, kind, value in fields:
                # The caller's own arrays and dictionaries, as upstream keeps
                # them, and a private copy of everything the fit derived.
                state[name] = (inputs[value] if kind is _INPUT else value.copy() if kind is _ARRAY
                               else dict(value) if kind is _DICT else value)
            return result
        self.misses += 1
        shown = False
        show = warnings.showwarning

        def showwarning(*details, **options):
            nonlocal shown
            shown = True
            return show(*details, **options)

        watched = _Watched(sys.stdout)
        warnings.showwarning, sys.stdout = showwarning, watched
        try:
            result = self.original(time, data, dataerr, airmass, prior, bounds, **kwargs)
        finally:
            if warnings.showwarning is showwarning:
                warnings.showwarning = show
            if sys.stdout is watched:
                sys.stdout = watched.stream
        # A fit that printed or warned would do so again, so it is never saved.
        if not shown and not watched.used and type(result) is self.original:
            self.save(key, result, inputs)
        return result

    def save(self, key, result, inputs):
        try:
            unchanged = _measurements(*(inputs[name] for name in ("time", "data", "dataerr", "airmass", "jd_times", "bounds")))
        except TypeError:
            return
        prior = inputs["prior"]
        if unchanged != key[:3] or any(type(value) not in _NUMBERS for value in prior.values()):
            return  # A later caller could not supply what this fit started from.
        slots = {id(value): name for name, value in inputs.items() if value is not None}
        fields, derived = [], []
        given = [inputs[name] for name in ("time", "data", "dataerr", "airmass", "jd_times") if inputs[name] is not None]
        for name, value in vars(result).items():
            if id(value) in slots:
                fields.append((name, _INPUT, slots[id(value)]))
            elif type(value) is np.ndarray and value.dtype.kind in "fiub":
                if any(np.may_share_memory(value, other) for other in given + derived):
                    return  # Views of one another cannot be handed out separately.
                derived.append(value)
                fields.append((name, _ARRAY, value.copy()))
            elif type(value) is dict and all(type(item) in _PLAIN for item in value.values()):
                fields.append((name, _DICT, dict(value)))
            elif type(value) in _PLAIN:
                fields.append((name, _VALUE, value))
            else:
                return  # An attribute this adapter cannot copy exactly.
        size = 2048 + sum(len(part) for part in key[0]) + sum(array.nbytes for array in derived)
        if size > self.max_bytes:
            return
        self.cache[key] = fields, dict(prior), size
        self.bytes += size
        while len(self.cache) > self.max_entries or self.bytes > self.max_bytes:
            _, (_, _, removed) = self.cache.popitem(last=False)
            self.bytes -= removed
