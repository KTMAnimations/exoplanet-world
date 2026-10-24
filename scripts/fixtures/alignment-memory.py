"""Exercise EXOTIC's real fallback at the dimensions of the production failure."""
def verify_alignment_memory():
    import ast
    import gc
    import importlib.util
    import json
    from pathlib import Path
    from types import SimpleNamespace
    import numpy as np
    from skimage.util import view_as_windows
    from browser_support import install_serial_runtime

    install_serial_runtime()
    from app import exotic_process
    from app import exotic_alignment
    assert exotic_alignment.host_median is not None, 'The host kernel was not installed'
    host_before = int(exotic_alignment.host_median.statistics.calls)
    source = Path(importlib.util.find_spec('exotic.exotic').origin)
    body = [node for node in ast.parse(source.read_text()).body
            if isinstance(node, ast.FunctionDef) and node.name == 'transformation']
    # In a monotonic field, the exact median of each 5x5 window is its central
    # pixel. This independently checks every output without an 800 MiB oracle.
    image = np.arange(2048 * 2048, dtype=np.float64).reshape(2048, 2048)
    images = np.stack([image, -image])
    calls = 0

    def find_transform(first, second):
        nonlocal calls
        calls += 1
        if calls % 2:
            raise ValueError('Exercise the upstream median fallback')
        assert first.shape == second.shape == (2044, 2044)
        assert np.array_equal(first, images[1, 2:-2, 2:-2])
        assert np.array_equal(second, images[0, 2:-2, 2:-2])
        return 'exact-transform', []

    namespace = {'np': np, 'view_as_windows': view_as_windows,
                 'aa': SimpleNamespace(find_transform=find_transform)}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(source), 'exec'), namespace)
    original = namespace['transformation']
    with exotic_process.accelerated_alignment(namespace):
        adapter = namespace['transformation'].__globals__['view_as_windows']
        assert adapter.workers == 1 and adapter.pool is None
        assert namespace['transformation'](images, 'large.fits') == 'exact-transform'
        assert len(adapter.cache) == 2
        # Content-identical copies reuse the private cache without retaining
        # source image arrays or giving downstream code mutable cache entries.
        assert namespace['transformation'](images.copy(), 'large-copy.fits') == 'exact-transform'
        assert len(adapter.cache) == 2 and adapter.cached_bytes <= adapter.cache_bytes
    assert namespace['transformation'] is original and adapter.cached_bytes == 0
    host_calls = int(exotic_alignment.host_median.statistics.calls) - host_before
    assert host_calls == 2, host_calls
    del images, image, namespace, adapter
    gc.collect()
    return json.dumps({'shape': [2048, 2048], 'exact': True, 'serial': True, 'fallback_calls': calls, 'host_calls': host_calls})


verify_alignment_memory()
