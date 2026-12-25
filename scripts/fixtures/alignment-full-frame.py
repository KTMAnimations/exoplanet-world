"""tests alignment on a full 4096 frame"""
def verify_full_frame_alignment():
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
    source = Path(importlib.util.find_spec('exotic.exotic').origin)
    body = [node for node in ast.parse(source.read_text()).body
            if isinstance(node, ast.FunctionDef) and node.name == 'transformation']
    #monotonic field median is the center
    images = np.empty((2, 4096, 4096), dtype=np.float64)
    images[0] = np.arange(4096 * 4096, dtype=np.float64).reshape(4096, 4096)
    np.negative(images[0], out=images[1])
    try:
        view_as_windows(images[0], (5, 5), step=1)
        full_view = True
    except ValueError:
        full_view = False
    calls = 0

    def find_transform(first, second):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ValueError('Exercise the upstream median fallback')
        assert first.shape == second.shape == (4092, 4092)
        assert np.array_equal(first, images[1, 2:-2, 2:-2])
        assert np.array_equal(second, images[0, 2:-2, 2:-2])
        return 'exact-transform', []

    namespace = {'np': np, 'view_as_windows': view_as_windows,
                 'aa': SimpleNamespace(find_transform=find_transform)}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(source), 'exec'), namespace)
    with exotic_process.accelerated_alignment(namespace):
        assert namespace['transformation'](images, 'full-frame.fits') == 'exact-transform'
    del images, namespace
    gc.collect()
    return json.dumps({'shape': [4096, 4096], 'exact': True, 'full_view_available': full_view, 'fallback_calls': calls})


verify_full_frame_alignment()
