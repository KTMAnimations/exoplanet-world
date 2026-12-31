"""share exact detections through browser registration"""
from collections import OrderedDict
import hashlib
import sys
import warnings

import numpy as np


_MAX_FRAMES = 4096
_MAX_PIXELS = 6 * 1024 ** 2
_detections = OrderedDict()
_pending = None
_owner = None


def _headroom():
    if sys.platform != "emscripten":
        return False
    from js import navigator
    from pyodide_js import _module
    return (getattr(navigator, "hardwareConcurrency", 0) >= 4 and getattr(navigator, "deviceMemory", 0) >= 8
            and _module.HEAPU8.byteLength < 1024 ** 3)


def _settings(library):
    import sep
    if (np.__version__ != "1.26.4" or library.__version__ != "2.6.2" or sep.__version__ != "1.4.1"
            or library.find_transform.__defaults__ != (50, 5, 5)):
        return None
    return (library.find_transform, library._find_sources, library._data, library._bw, library._mask,
            sep.Background, sep.extract, sep.get_extract_pixstack(),
            sep.get_sub_object_limit(), tuple(np.geterr().items()))


def _eligible(data):
    return (type(data) is np.ndarray and data.ndim == 2 and data.flags.c_contiguous
            and data.dtype.kind == "f" and data.itemsize in (4, 8)
            and min(data.shape) >= 32 and data.size <= _MAX_PIXELS)


def clear_sources():
    global _owner, _pending
    _owner = _pending = None
    _detections.clear()


def offer_frame(owner, data):
    global _owner, _pending
    _pending = None
    if owner != _owner:
        _detections.clear()
        _owner = owner
    try:
        if _eligible(data) and data.flags.owndata and _headroom():
            _pending = data
    except Exception:
        pass  #optional headroom information unavailable


def finish_frame(idle):
    global _pending
    data, _pending = _pending, None
    return bool(idle and data is not None and _warm_sources(data) is not None)


def _index(data):
    if not _eligible(data):
        return None
    #samples only reject cache misses
    sampled = data[::data.shape[0] // 16, ::data.shape[1] // 16].astype("f4")
    return data.shape, hashlib.blake2b(sampled, digest_size=16).digest()


def _signature(image):
    #all bytes actually passed to sep
    return hashlib.blake2b(image, digest_size=32).digest()


def _warm_sources(data):
    try:
        if not _headroom():
            return
        import astroalign
        settings = _settings(astroalign)
        if settings is None:
            return
        with warnings.catch_warnings(), np.errstate(invalid="raise", over="raise"):
            warnings.simplefilter("error")
            index = _index(data)
            if index is None:
                return
            pixels = np.asarray(data, dtype=np.float32)
            signature = _signature(pixels)
            points = astroalign._find_sources(pixels, detection_sigma=5, min_area=5, mask=None)[:50]
        if (type(points) is not np.ndarray or points.dtype != np.float64 or not 3 <= len(points) <= 50
                or points.shape[1:] != (2,) or not np.isfinite(points).all()):
            return
        points = points.copy()
        points.flags.writeable = False
        _detections[index] = settings, signature, points
        if len(_detections) > _MAX_FRAMES:
            _detections.popitem(last=False)
        return points
    except Exception:
        pass  #registration still performs ordinary detection


def retain_diagnostics(dataset):
    """share detections only within calibrated archives"""
    global _owner
    try:
        if not _headroom():
            return False
        from .archive_providers import calibrated_dataset
        if not calibrated_dataset(dataset):
            return False
        if not isinstance(_owner, tuple) or _owner[0] != dataset.parent:
            clear_sources()
            _owner = dataset.parent, None
        return True
    except Exception:
        return False


def prepared_sources(library, data, *, retain=False):
    if _detections or retain:
        try:
            settings = _settings(library)
            with np.errstate(invalid="raise", over="raise"):
                index = _index(data)
                entry = _detections.get(index)
                if (entry is not None and entry[0] == settings
                        and entry[1] == _signature(np.asarray(data, dtype=np.float32))):
                    return entry[2] if retain else _detections.pop(index)[2]
            if retain and index is not None and settings is not None:
                points = _warm_sources(data)
                if points is not None:
                    return points
        except Exception:
            pass  #unrecognized input stays on astroalign
    return data
