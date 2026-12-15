"""Report the pinned startup's existing work without changing its results."""
from contextlib import contextmanager
from functools import wraps


PREFIX = "EXOPLANET_WORLD_STAGE: "


def report(percent, message):
    try:
        print(f"{PREFIX}{percent}\t{message}", flush=True)
    except OSError:
        pass  # Progress output must not interrupt a scientific calculation.


def registration_frames(files):
    """The CLI asks for its next filename only after the current frame's photometry."""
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
                    report(29, "Checking WCS and comparison stars")
            return result
        return run

    replace("get_ld_values", limb_darkening)
    replace("corruption_check", check_inputs)
    replace("img_time_bjd_tdb", timestamp)
    try:
        yield
    finally:
        namespace.update(originals)
