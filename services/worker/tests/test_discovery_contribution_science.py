import copy
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from app.discovery import archive, science, search_cache
from app.discovery.contribution_science import checksum, finish, load_inputs, prepare_inputs, regenerate, traces_agree, validate_trace


def uncached(curves, known, options, progress, compute):
    return compute(curves, known, options, progress)


class ContributionNumerics(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.env = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT':self.directory.name})
        self.env.start()
        rng = np.random.default_rng(1732)
        time = np.arange(0, 6, 5/1440) + 1600
        flux = 1 + rng.normal(0, .0005, len(time))
        flux[abs(science.phase(time, .823, 1600.2)) < .035] -= .004
        self.curves = [dict(time=time, flux=flux, raw=flux.copy(), error=np.full(len(time), .0005),
            sector=np.full(len(time), 12), metadata={'input_cadences':len(time),'retained_cadences':len(time),'sector':12})]
        self.metadata = {'options':dict(period_min=.5,period_max=2.,trend_days=2.,mask_known=False,reference_sectors=[12]),
                         'known':{'signals':[],'checks':[]}}
        self.cache = patch.object(search_cache, 'cached_enhanced_search', uncached)
        self.cache.start()

    def tearDown(self):
        self.cache.stop(); self.env.stop(); self.directory.cleanup()

    def original(self):
        trace = []
        peak = science._peak
        def record(*args, **kwargs):
            answer = peak(*args, **kwargs)
            trace.append(answer[0])
            return answer
        with patch.object(science, '_peak', record):
            result = science.search(self.curves, self.metadata['known'], self.metadata['options'], lambda *_:None)
        return result, trace

    def test_browser_preparation_selects_recent_dates_and_keeps_requested_reference(self):
        available = [{'sequence_number': sector, 't_max': 60000 + sector * 30}
                     for sector in range(1, 12)] + [{'sequence_number': 1751, 't_max': 60065}]
        requested = [{**available[0], 'dataURL': 'explicit-version'}]
        request = {'targets': ['123'], 'sectors': [1], 'products': requested, 'source': 'auto',
                   'period_min': .5, 'period_max': 2., 'trend_days': 2., 'mask_known': False}
        def curve(path, product, target):
            original = copy.deepcopy(self.curves[0])
            original['metadata']['sector'] = product['sequence_number']
            original['sector'][:] = product['sequence_number']
            return original
        with patch.object(archive, 'select_manifest_products', return_value=requested), \
             patch.object(archive, 'host_products', return_value=available), \
             patch.object(archive, 'star_details', return_value={'123': {'radius': 1.}}), \
             patch.object(archive, 'known_signals', return_value={'signals': []}), \
             patch.object(archive, 'download_product', return_value=Path('fixture.fits')), \
             patch.object(science, 'load_curve', side_effect=curve):
            prepare_inputs(self.directory.name, request)
        _, metadata = load_inputs(Path(self.directory.name) / 'browser-inputs.npz')
        self.assertEqual([p['sequence_number'] for p in metadata['products']], [1, *range(4, 12)])
        self.assertEqual(metadata['products'][0], requested[0])
        self.assertEqual(metadata['coverage']['omitted_sectors'], [2, 3, 1751])

    def test_quorum_replays_original_cadences_and_candidate_measurements(self):
        original, trace = self.original()
        result, verification = regenerate(self.curves, self.metadata, [trace, copy.deepcopy(trace)], seed=24)
        self.assertFalse(verification['full_native_audit'], verification)
        self.assertEqual(original['candidates'], result['candidates'])
        np.testing.assert_array_equal(original['csv_data'], result['csv_data'])
        for lane in original['lane_data']:
            np.testing.assert_array_equal(original['lane_data'][lane]['rows'], result['lane_data'][lane]['rows'])
        self.assertFalse(verification['validated_planet'])

    def test_corrupt_agreed_measurement_forces_full_native_search(self):
        original, trace = self.original()
        trace[0]['power'] *= 2
        from app.discovery import legacy_search
        with patch.object(legacy_search, 'search', wraps=legacy_search.search) as reference:
            result, verification = regenerate(self.curves, self.metadata, [trace, copy.deepcopy(trace)])
        self.assertEqual(reference.call_count, 1, 'Fallback repeated the completed reference search')
        self.assertTrue(verification['full_native_audit'])
        self.assertEqual(original['candidates'], result['candidates'])
        self.assertEqual(result['analysis_lanes']['enhanced'].get('status'), None)

    def test_empty_or_disagreeing_proposals_do_not_skip_expanded_search(self):
        original, trace = self.original()
        other = copy.deepcopy(trace); other[0]['period'] *= 1.01
        for proposals in ([[], []], [trace], [trace, other]):
            with self.subTest(proposals=len(proposals)):
                result, verification = regenerate(self.curves, self.metadata, proposals)
                self.assertTrue(verification['full_native_audit'])
                self.assertEqual(original['candidates'], result['candidates'])

    def test_truncated_agreed_trace_cannot_silently_drop_the_expanded_lane(self):
        original, trace = self.original()
        self.assertGreater(len(trace), 1)
        truncated = trace[:1]
        result, verification = regenerate(self.curves, self.metadata, [truncated, copy.deepcopy(truncated)])
        self.assertTrue(verification.get('partial_native_fallback'))
        self.assertEqual(verification['checked_browser_peaks'], 1)
        self.assertEqual(original['candidates'], result['candidates'])

    def test_trace_is_bounded_and_contains_measurements_only(self):
        self.assertFalse(traces_agree([], [{'period':1.,'duration':.1,'transit_time':1600.,'power':8.}]))
        for trace in ([{}], [{'period':True,'duration':.1,'transit_time':1600.,'power':8.}],
                      [{'period':1.,'duration':.1,'transit_time':float('nan'),'power':8.}]):
            with self.assertRaises(ValueError): validate_trace(trace)

    def test_browser_preserves_expanded_trace_without_repeating_native_reference(self):
        _result, expected = self.original()
        path = Path(__file__).resolve().parents[2] / 'browser_runner' / 'discovery_engine.py'
        spec = importlib.util.spec_from_file_location('browser_discovery_engine', path)
        engine = importlib.util.module_from_spec(spec); spec.loader.exec_module(engine)
        source = Path(self.directory.name) / 'inputs.npz'
        metadata = {**self.metadata, 'curves': [curve['metadata'] for curve in self.curves]}
        arrays = {f'{index}_{name}':curve[name] for index,curve in enumerate(self.curves)
                  for name in ['time','flux','raw','error','sector']}
        np.savez_compressed(source, metadata=np.asarray(json.dumps(metadata)), **arrays)
        with patch('app.discovery.legacy_search.search', side_effect=AssertionError('Reference work belongs on the server')):
            actual = json.loads(engine.search_assignment(source, lambda *_:None))
        self.assertFalse(actual['native_required'])
        self.assertEqual(expected, actual['trace'])

    def test_recorded_wasm_peak_ties_regenerate_identical_native_measurements(self):
        fixtures = json.loads((Path(__file__).parent/'fixtures/discovery-browser-peak-ties.json').read_text())
        for fixture in fixtures['cases']:
            with self.subTest(seed=fixture['seed']):
                time = self.curves[0]['time']
                flux = 1 + np.random.default_rng(fixture['seed']).normal(0,.0005,len(time))
                flux[abs(science.phase(time,.823,1600.2))<.035] -= .004
                self.curves[0].update(flux=flux,raw=flux.copy())
                expected = science.search(self.curves,self.metadata['known'],self.metadata['options'],lambda *_:None)
                trace = fixture['trace']
                actual,verification = regenerate(self.curves,self.metadata,[trace,copy.deepcopy(trace)],seed=27)
                self.assertFalse(verification['full_native_audit'],verification)
                self.assertEqual(expected['candidates'],actual['candidates'])
                np.testing.assert_array_equal(expected['csv_data'],actual['csv_data'])

    def test_finished_contribution_retains_native_product_and_coverage_provenance(self):
        _expected, trace = self.original()
        directory = Path(self.directory.name)
        metadata = {**self.metadata, 'target': '12345', 'star': {}, 'products': [{'sequence_number': 12}],
                    'coverage': {'expanded': True, 'requested_sectors': [12], 'omitted_sectors': [1]},
                    'curves': [curve['metadata'] for curve in self.curves]}
        arrays = {f'{index}_{name}': curve[name] for index, curve in enumerate(self.curves)
                  for name in ['time', 'flux', 'raw', 'error', 'sector']}
        np.savez_compressed(directory/'browser-inputs.npz', metadata=np.asarray(json.dumps(metadata)), **arrays)
        (directory/'browser-proposals.json').write_text(json.dumps([{'trace': trace}, {'trace': trace}]))
        request = {**metadata['options'], 'source': 'auto', 'sectors': [12],
                   'browser_inputs': {'sha256': checksum(directory/'browser-inputs.npz')}, 'browser_challenge_seed': 24}
        with patch('app.discovery.reports.build_reports'), patch('app.discovery.process.finish_tce_checks'):
            finish(directory, request, lambda *_: None)
        saved = json.loads((directory/'result-12345.json').read_text())
        self.assertGreater(saved['created_at'], 0)
        self.assertEqual(saved['selected_products'], metadata['products'])
        self.assertEqual(saved['initial_coverage']['archive_selection'], metadata['coverage'])
        self.assertEqual(saved['products'], metadata['curves'])
        self.assertTrue((directory/'curve-12345.npz').is_file())


if __name__ == '__main__':
    unittest.main()
