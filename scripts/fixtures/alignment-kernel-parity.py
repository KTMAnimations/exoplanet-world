"""Independent NumPy oracle for the actual optional host/interpreter boundary."""
def verify_alignment_kernel():
    import hashlib
    import json
    import pickle
    import random
    import warnings
    import numpy as np
    from skimage.util import view_as_windows
    from app import exotic_alignment

    host = exotic_alignment.host_median
    assert host is not None, 'The host kernel was not installed'
    before_calls = int(host.statistics.calls)
    rng_state = pickle.dumps((np.random.get_state(), random.getstate()))
    rng = np.random.default_rng(51)
    cases = []
    for shape in ((5, 5), (5, 6), (6, 7), (17, 19), (45, 62)):
        image = rng.normal(size=shape)
        cases.extend([image, image.T, image[:, ::-1], np.round(image),
                      np.zeros(shape), np.full(shape, -0.), np.full(shape, np.nan)])
        for probability in (.01, .2, .8):
            masked = image.copy()
            masked[rng.random(shape) < probability] = np.nan
            cases.append(masked)
        cases.append(rng.choice(np.array([np.nextafter(0., 1.), -np.nextafter(0., 1.),
                                          np.finfo(float).max, -np.finfo(float).max, -0., 0.]), size=shape))
    for index, image in enumerate(cases):
        before = image.tobytes()
        for policy in ('warn', 'raise', 'call'):
            old = np.geterrcall()
            events = []
            np.seterrcall(lambda *args: events.append(args))
            try:
                with np.errstate(all=policy), warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter('always')
                    expected = np.median(view_as_windows(image, (5, 5)), axis=(2, 3))
                    expected_events = events[:]
                    expected_warnings = [(type(w.message), str(w.message)) for w in caught]
                    events.clear(); caught.clear()
                    actual = exotic_alignment._compiled_median(image)
                assert actual is not None and actual.tobytes() == expected.tobytes(), (index, policy)
                assert events == expected_events
                assert [(type(w.message), str(w.message)) for w in caught] == expected_warnings
            finally:
                np.seterrcall(old)
        assert image.tobytes() == before
    calls = int(host.statistics.calls) - before_calls
    assert calls == len(cases) * 3, calls
    image = np.ones((13, 14))
    for bits in (0x7ff0000000000000, 0xfff0000000000000, 0x7ff8000000000012,
                 0xfff8000000000000, 0x7ff0000000000001):
        image.view(np.uint64)[2, 3] = bits
        before = image.tobytes()
        assert exotic_alignment._compiled_median(image) is None
        assert image.tobytes() == before
    assert int(host.statistics.calls) - before_calls == calls
    assert pickle.dumps((np.random.get_state(), random.getstate())) == rng_state
    # Missing optional acceleration still computes the same scientific value.
    exotic_alignment.host_median = None
    try:
        image = cases[0]
        assert exotic_alignment._compiled_median(image).tobytes() == np.median(view_as_windows(image, (5, 5)), axis=(2, 3)).tobytes()
    finally:
        exotic_alignment.host_median = host
        host.release()
    return json.dumps({'cases': len(cases), 'policies': 3, 'host_calls': calls,
                       'exact': True, 'rng_exact': True, 'fallback_exact': True})


verify_alignment_kernel()
