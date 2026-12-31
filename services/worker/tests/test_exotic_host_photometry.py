import gc
import json
import weakref
from unittest.mock import patch

import numpy as np

from app import exotic_host_photometry as host
from app.exotic_aperture_cache import measure_frame
from test_exotic_centroids import image_helpers


def grid(kernel, pixels, centers, apers=None, annuli=None):
    apers = np.linspace(1.5, 6, 20) if apers is None else apers
    annuli = np.linspace(6, 15, 19) if annuli is None else annuli
    i = 0
    psf_data = {('target' if index == 0 else f'comp{index}'): np.asarray([center])
                for index, center in enumerate(centers)}
    exotic_infoDict = {'comp_stars': centers[1:]}
    values = []
    for r in apers:
        for dr in annuli:
            for index, (xc, yc) in enumerate(centers):
                values.append(kernel(pixels, index, xc, yc, r, dr))
    return np.asarray(values)


def setup():
    original = image_helpers()[0]['aperPhot']
    adapter = host.HostPhotometry(original, grid.__code__)
    pixels = np.random.default_rng(79).normal(1000, 25, (512, 512))
    centers = [(230.125, 240.75), (100.125, 180.75)]
    return original, adapter, pixels, centers


def test_independent_batch_matches_all_original_trials_and_resets_for_each_frame():
    original, adapter, pixels, centers = setup()
    measure, events = host.worker_kernel()
    calls = []
    def batch(data, coordinates, pairs, spec):
        assert json.loads(spec)['dtype'] == data.dtype.str
        calls.append((coordinates.copy(), pairs.copy()))
        values = measure(data, coordinates, pairs)
        assert not events.emitted
        return values.tobytes()
    with patch.object(host, 'host_measure', batch):
        for frame in (pixels, pixels.astype('>f8'), pixels + 500):
            assert grid(adapter, frame, centers).tobytes() == grid(original, frame, centers).tobytes()
    assert len(calls) == 3
    assert len(adapter.results) == 760
    reference = weakref.ref(frame)
    del frame
    gc.collect()
    assert reference() is None


def test_warned_failed_or_malformed_batch_falls_back_once_and_keeps_geometry_caches():
    original, adapter, pixels, centers = setup()
    for returned in (None, b'', b'invalid'):
        with patch.object(host, 'host_measure', return_value=returned) as batch:
            data = pixels.copy()
            assert grid(adapter, data, centers).tobytes() == grid(original, data, centers).tobytes()
            batch.assert_called_once()
            background = adapter.cached.__globals__['skybg_phot']
            assert background.cache
            assert background.data_ref() is data
    with patch.object(host, 'host_measure', side_effect=RuntimeError('Transport unavailable')) as batch:
        assert grid(adapter, pixels.copy(), centers).tobytes() == grid(original, pixels, centers).tobytes()
        batch.assert_called_once()


def test_other_callers_mutable_images_and_unrecognized_grids_keep_upstream_behavior():
    original, adapter, pixels, centers = setup()
    with patch.object(host, 'host_measure', side_effect=AssertionError('Unsupported host batch')):
        for delta in (0, 250):
            pixels += delta
            actual = adapter(pixels, 0, *centers[0])
            assert actual == original(pixels, 0, *centers[0])
        assert grid(adapter, pixels, centers, apers=np.array([2., 3.])).tobytes() == grid(original, pixels, centers, apers=np.array([2., 3.])).tobytes()
        small = pixels[:200, :200].copy()
        assert grid(adapter, small, [(100., 100.), (150., 150.)]).tobytes() == grid(original, small, [(100., 100.), (150., 150.)]).tobytes()


def test_large_star_crops_preserve_ties_neighbors_and_distinct_backgrounds():
    original, adapter, _, _ = setup()
    measure, events = host.worker_kernel()
    centers = [(472.5, 651.5), (855.5, 110.5), (np.nextafter(523.5, np.inf), 193.75)]
    data = np.random.default_rng(517).normal(155, 7, (1024, 1176))
    data[:300] += 219
    data[668, 472] = np.nan
    sizes = []

    def batch(pixels, coordinates, pairs, spec):
        assert json.loads(spec)['shape'] == list(pixels.shape)
        assert pixels.dtype.str == json.loads(spec)['dtype']
        assert pixels.ndim == 3 and pixels.shape[0] == len(centers)
        sizes.append(pixels.nbytes)
        values = measure(pixels, coordinates, pairs)
        assert not events.emitted
        return values.tobytes()

    with patch.object(host, 'host_measure', batch):
        for frame in (data, data.astype('>f8')):
            expected = grid(original, frame, centers)
            actual = grid(adapter, frame, centers)
            assert actual.tobytes() == expected.tobytes()
            assert len(adapter.results) == 1140
    assert len(sizes) == 2 and max(sizes) < data.nbytes // 100


def test_full_frame_retained_for_edges_large_boxes_or_roundoff():
    data = np.zeros((1024, 1024))
    pairs = np.array([[1.5, 5.], [6., 22.]])
    for x, radius in [(0., 2.), (1014., 3.), (411., 200.), (np.nan, 3.),
                      (512.25, np.nextafter(5.25, np.inf) + 1e-14)]:
        coords = np.array([[0., x, 512.75], [1., 64., 320.]])
        trials = np.vstack((pairs, [radius, 2.]))
        pixels, centers = host.star_windows(data, coords, trials)
        assert pixels is data and centers is coords

def test_actual_grid_and_parameter_bits_are_sent_without_rounding_or_json_numbers():
    _, adapter, pixels, centers = setup()
    centers[0] = (np.nextafter(230.125, np.inf), -0.)
    apers = np.linspace(1.5, 6, 20) * 1.23456789012345
    annuli = np.linspace(6, 15, 19) * 1.23456789012345
    calls = []
    def batch(data, coordinates, pairs, spec):
        calls.append((coordinates.copy(), pairs.copy()))
        return np.full((2, 380, 2), 1.).tobytes()
    with patch.object(host, 'host_measure', batch):
        grid(adapter, pixels, centers, apers, annuli)
    coordinates, pairs = calls[0]
    assert coordinates.tobytes() == np.asarray([(0, *centers[0]), (1, *centers[1])], dtype=float).tobytes()
    assert pairs.tobytes() == np.asarray([(r, dr) for r in apers for dr in annuli]).tobytes()


def _frame(kernel, pixels, psf_data, aper_data, i=1):
    apers = np.linspace(1.5, 6, 20)
    annuli = np.linspace(6, 15, 19)
    exotic_infoDict = {'comp_stars': list(psf_data)[1:]}
    return measure_frame(kernel, pixels, i, psf_data, aper_data, len(exotic_infoDict['comp_stars']))


def _inputs(centers):
    psf = {name: np.full((2, 7), np.nan) for name in ('target', 'comp1', 'comp2')}
    psf['target'][1, :2], psf['comp2'][1, :2] = centers
    outputs = {name + suffix: np.full((2, 20, 19), -1.) for name in psf for suffix in ('', '_bg')}
    return psf, outputs


def _compare(outputs, expected):
    rows = expected.reshape(20, 19, 2, 2)
    for k, suffix in enumerate(('', '_bg')):
        assert outputs['target' + suffix][1].tobytes() == rows[:, :, 0, k].tobytes()
        assert outputs['comp2' + suffix][1].tobytes() == rows[:, :, 1, k].tobytes()
        assert outputs['comp1' + suffix][1].tobytes() == np.full((20, 19), np.nan).tobytes()
    assert all(np.all(v[0] == -1) for v in outputs.values())


def test_host_grid_places_results_directly_and_preserves_missing_star():
    original, _, pixels, centers = setup()
    adapter = host.HostPhotometry(original, _frame.__code__)
    measure, events = host.worker_kernel()
    psf, outputs = _inputs(centers)
    order = []

    def batch(data, coordinates, pairs, spec):
        order.append(coordinates[:, 0].tolist())
        values = measure(data, coordinates, pairs)
        assert not events.emitted
        return values.tobytes()

    with patch.object(host, 'host_measure', batch):
        for frame in (pixels, (pixels + 40).astype('>f8')):
            assert _frame(adapter, frame, psf, outputs)
            _compare(outputs, grid(original, frame, centers))
            assert not adapter.results
            assert '_frame_grid' not in vars(adapter)
    assert order == [[0, 2], [0, 2]]


def test_unavailable_host_or_failed_batch_uses_serial_grid_without_retrying_transport():
    original, _, pixels, centers = setup()
    adapter = host.HostPhotometry(original, _frame.__code__)
    expected = grid(original, pixels, centers)
    for failed in (None, b'invalid', b''):
        psf, outputs = _inputs(centers)
        with patch.object(host, 'host_measure', return_value=failed) as batch:
            assert _frame(adapter, pixels.copy(), psf, outputs)
            batch.assert_called_once()
        _compare(outputs, expected)
    assert '_frame_grid' in vars(adapter)
    psf, outputs = _inputs(centers)
    with patch.object(host, 'host_measure', None):
        assert _frame(adapter, pixels, psf, outputs)
    _compare(outputs, expected)


def test_malformed_grid_never_submits_or_partially_writes_a_frame():
    original, _, pixels, centers = setup()
    adapter = host.HostPhotometry(original, _frame.__code__)
    with patch.object(host, 'host_measure') as batch:
        psf, outputs = _inputs(centers)
        outputs['comp2'] = outputs['target']
        assert not _frame(adapter, pixels, psf, outputs)
        assert all(np.all(v == -1) for v in outputs.values())
        psf, outputs = _inputs(centers)
        outputs['comp2_bg'].flags.writeable = False
        assert not _frame(adapter, pixels, psf, outputs)
        assert all(np.all(v == -1) for v in outputs.values())
        batch.assert_not_called()
