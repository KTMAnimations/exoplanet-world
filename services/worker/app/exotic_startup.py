"""EXOTIC startup progress and stellar model selection."""
from contextlib import contextmanager
from functools import wraps

if __package__:
    from . import wd1856
    from .exotic_timing import cache_ephemeris
else:
    import wd1856
    from exotic_timing import cache_ephemeris


PREFIX = "EXOPLANET_WORLD_STAGE: "


def report(percent, message):
    try:
        print(f"{PREFIX}{percent}\t{message}", flush=True)
    except OSError:
        pass  #progress output must not interrupt calculation


def registration_frames(files):
    """cli asks next filename after photometry"""
    total = len(files)
    if total:
        report(30, f"Registered 0 of {total} frames")
    for i, filename in enumerate(files):
        yield i, filename
        report(30 + round(45 * (i + 1) / total), f"Registered {i + 1} of {total} frames")


@contextmanager
def startup_progress(namespace):
    originals = {}
    timestamps = [0, 0]

    def replace(name, decorate):
        original = namespace.get(name)
        if callable(original):
            originals[name] = original
            namespace[name] = decorate(original)

    def limb_darkening(original):
        @wraps(original)
        def run(*args, **kwargs):
            report(24, "Calculating limb darkening")
            planet = args[0] if args else kwargs.get("planet_dict")
            info = args[1] if len(args) > 1 else kwargs.get("info_dict")
            if isinstance(planet, dict) and isinstance(info, dict) and wd1856.matches(planet):
                return wd1856.get_ld_values(namespace, planet, info)
            return original(*args, **kwargs)
        return run

    def check_inputs(original):
        @wraps(original)
        def run(files):
            total = len(files)
            report(26, f"Checking EXOTIC FITS 0 of {total}")

            def tracked():
                for index, file in enumerate(files, 1):
                    yield file
                    if index % 20 == 0 or index == total:
                        report(26, f"Checking EXOTIC FITS {index} of {total}")

            result = original(tracked())
            timestamps[:] = [0, len(result)]
            report(27, f"Reading EXOTIC timestamps 0 of {len(result)}")
            return result
        return run

    def timestamp(original):
        @wraps(original)
        def run(*args, **kwargs):
            result = original(*args, **kwargs)
            completed, total = timestamps
            if completed < total:
                completed += 1
                timestamps[0] = completed
                if completed % 20 == 0 or completed == total:
                    report(27, f"Reading EXOTIC timestamps {completed} of {total}")
                if completed == total:
                    if release:
                        release()
                    report(29, "Checking WCS and comparison stars")
            return result
        return run

    replace("get_ld_values", limb_darkening)
    replace("corruption_check", check_inputs)
    replace("img_time_bjd_tdb", timestamp)
    release = cache_ephemeris(namespace)
    try:
        yield
    finally:
        namespace.update(originals)
        if release:
            release()
