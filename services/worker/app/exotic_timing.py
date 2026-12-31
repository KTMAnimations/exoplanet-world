"""reuse the requested ephemeris across timestamps"""
import sys
from types import FunctionType


def _bind(function, **local):
    copy = FunctionType(function.__code__, {**function.__globals__, **local}, function.__name__,
                        function.__defaults__, function.__closure__)
    copy.__kwdefaults__ = function.__kwdefaults__
    return copy


class _EarthPosition:
    def __init__(self, original, state):
        self.original, self.state = original, state
        self.kernel = None

    def __call__(self, body, time, ephemeris=None):
        state = self.state
        if (body != "earth" or ephemeris != "de430" or state._value != "builtin"
                or state._kernel is not self.kernel):
            return self.original(body, time, ephemeris=ephemeris)
        try:
            #astropy checks object identity here
            with state.set(ephemeris):
                self.kernel = state._kernel
                return self.original(body, time, ephemeris=ephemeris)
        except BaseException:
            self.close()
            raise

    def close(self):
        kernel, self.kernel = self.kernel, None
        if kernel is not None and self.state._kernel is kernel and self.state._value == "builtin":
            self.state.get()


def cache_ephemeris(namespace):
    #scope changes to one wasm interpreter
    original = namespace.get("JDUTC_to_BJDTDB")
    if sys.platform != "emscripten" or not isinstance(original, FunctionType):
        return
    try:
        import astropy
        import barycorrpy
        from astropy.coordinates import get_body_barycentric_posvel, solar_system_ephemeris
        from barycorrpy import utc_tdb

        if (astropy.__version__ != "6.0.1" or barycorrpy.__version__ != "0.4.4"
                or original is not utc_tdb.JDUTC_to_BJDTDB
                or utc_tdb.get_body_barycentric_posvel is not get_body_barycentric_posvel
                or solar_system_ephemeris._value != "builtin" or solar_system_ephemeris._kernel is not None):
            return
        position = _EarthPosition(get_body_barycentric_posvel, solar_system_ephemeris)
        single = _bind(utc_tdb._JDUTC_to_BJDTDB, get_body_barycentric_posvel=position)
        converted = _bind(original, _JDUTC_to_BJDTDB=single)
    except (AttributeError, ImportError, MemoryError, TypeError):
        return

    namespace["JDUTC_to_BJDTDB"] = converted

    def release():
        if namespace.get("JDUTC_to_BJDTDB") is converted:
            namespace["JDUTC_to_BJDTDB"] = original
        position.close()

    return release
