"""Keep optional diagnostic renderers from discarding a valid reduction."""
from contextlib import contextmanager
from functools import wraps


@contextmanager
def optional_diagnostics(namespace):
    originals = {}
    for name in ("plot_fov", "plot_centroids", "plot_flux", "plot_obs_stats"):
        original = namespace.get(name)
        if not callable(original):
            continue
        originals[name] = original

        def renderer(original, name):
            @wraps(original)
            def render(*args, **kwargs):
                import matplotlib.pyplot as plt
                previous = set(plt.get_fignums())
                try:
                    return original(*args, **kwargs)
                except (ValueError, IndexError, TypeError, RuntimeError) as error:
                    namespace["log"].warning("Optional %s diagnostic unavailable: %s", name, error)
                    return None
                finally:
                    for figure in set(plt.get_fignums()) - previous:
                        plt.close(figure)
            return render

        namespace[name] = renderer(original, name)
    try:
        yield
    finally:
        namespace.update(originals)
