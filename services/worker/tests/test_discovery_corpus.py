"""Keep corpus labels, splits, units and denominators independent of detection."""
import importlib.util
import argparse
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('corpus_benchmark', ROOT / 'scripts/benchmark-discovery-corpus.py')
corpus = importlib.util.module_from_spec(spec)
spec.loader.exec_module(corpus)


class CorpusTests(unittest.TestCase):
    def test_coverage_denominator_ignores_algorithm_exclusion_mask(self):
        import numpy as np
        host = {'tic': '123', 'references': [{'pl_name': 'Planet', 'pl_orbper': 3.,
            'pl_tranmid': 2457000.5, 'pl_trandur': 2., 'label': 'confirmed', 'source': 'fixture'}]}
        summary = {'state': 'complete', 'planets': [{'period_in_search_range': True}]}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            times = np.array([.49, .51, 3.49, 3.51, 6.49, 6.51])
            np.savetxt(folder / 'curve-123.csv', np.column_stack([times, np.zeros(len(times))]),
                delimiter=',', header='time_btjd,included_in_search', comments='')
            with patch.object(corpus.pilot, 'summarize_case', return_value=summary):
                result = corpus.grade_references(folder, host)
            self.assertEqual(result['planets'][0]['covered_reference_events'], 3)
            self.assertTrue(result['planets'][0]['in_scope_with_two_events'])
            self.assertIn('without_search_mask', result['coverage_basis'])

    def test_frozen_pre_search_times_take_precedence_over_final_cadences(self):
        import numpy as np
        host = {'tic': '123', 'references': [{'pl_name': 'Planet', 'pl_orbper': 3.,
            'pl_tranmid': 2457000.5, 'pl_trandur': 2., 'label': 'confirmed', 'source': 'fixture'}]}
        summary = {'state': 'complete', 'planets': [{'period_in_search_range': True}]}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            np.savez_compressed(folder / 'coverage-123-1.npz', time_btjd=[.49,.51,3.49,3.51])
            with patch.object(corpus.pilot, 'summarize_case', return_value=summary):
                result = corpus.grade_references(folder, host)
            self.assertEqual(result['planets'][0]['covered_reference_events'], 2)
            self.assertEqual(result['coverage_basis'], 'archive_quality_times_before_search')

    def test_internal_period_cap_cannot_change_requested_scope_denominator(self):
        import numpy as np
        host = {'tic': '123', 'references': [{'pl_name': 'Planet', 'pl_orbper': 14.,
            'pl_tranmid': 2457000.5, 'pl_trandur': 2., 'label': 'confirmed', 'source': 'fixture'}]}
        summary = {'state': 'complete', 'planets': [{'period_in_search_range': False}]}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            np.savez_compressed(folder / 'coverage-123-1.npz', time_btjd=[.49,.51,14.49,14.51])
            (folder / 'job.json').write_text(json.dumps({'period_min': .5, 'period_max': 15}))
            with patch.object(corpus.pilot, 'summarize_case', return_value=summary):
                result = corpus.grade_references(folder, host)
            row = result['planets'][0]
            self.assertFalse(row['period_in_search_range'])
            self.assertTrue(row['period_in_requested_range'])
            self.assertTrue(row['in_scope_with_two_events'])

    def test_later_followup_cannot_enlarge_initial_detection_denominator(self):
        import numpy as np
        host = {'tic': '123', 'references': [{'pl_name': 'Planet', 'pl_orbper': 3.,
            'pl_tranmid': 2457000.5, 'pl_trandur': 2., 'label': 'confirmed', 'source': 'fixture'}]}
        summary = {'state': 'complete', 'products': [{'sector': 1}],
                   'planets': [{'period_in_search_range': True}]}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            np.savez_compressed(folder / 'coverage-123-1.npz', time_btjd=[.49,.51])
            np.savez_compressed(folder / 'coverage-123-2.npz', time_btjd=[3.49,3.51])
            with patch.object(corpus.pilot, 'summarize_case', return_value=summary):
                result = corpus.grade_references(folder, host)
            self.assertEqual(result['planets'][0]['covered_reference_events'], 1)
            self.assertFalse(result['planets'][0]['in_scope_with_two_events'])

    def test_planet_depth_units_and_duplicate_reference(self):
        rows = corpus.make_hosts([
            {'tic_id': 'TIC 123', 'pl_name': 'Planet b', 'pl_orbper': 3, 'pl_trandep': .02}], [
            {'tid': 123, 'toi': '1.01', 'pl_orbper': 3, 'tfopwg_disp': 'CP', 'pl_trandep': 200}])
        self.assertEqual(len(rows[0]['references']), 1)
        self.assertEqual(rows[0]['references'][0]['depth_ppm'], 200)
        self.assertEqual(rows[0]['stratum'], 'confirmed-shallow')

    def test_candidates_are_unknown_and_fp_label_is_signal_specific(self):
        rows = corpus.make_hosts([], [
            {'tid': 123, 'toi': '1.01', 'pl_orbper': 3, 'tfopwg_disp': 'FP'},
            {'tid': 123, 'toi': '1.02', 'pl_orbper': 7, 'tfopwg_disp': 'PC'}])
        self.assertEqual([r['label'] for r in rows[0]['references']], ['false-positive', 'candidate'])
        self.assertEqual(rows[0]['stratum'], 'false-positive')

    def test_half_period_is_not_deduplicated_as_same_catalog_signal(self):
        rows = corpus.make_hosts([
            {'tic_id': 'TIC 123', 'pl_name': 'Planet b', 'pl_orbper': 6}], [
            {'tid': 123, 'toi': '1.01', 'pl_orbper': 3, 'tfopwg_disp': 'FP'}])
        self.assertEqual(len(rows[0]['references']), 2)

    def test_conflicting_confirmed_ephemeris_does_not_invent_an_extra_planet(self):
        rows = corpus.make_hosts([{'tic_id': 'TIC 123', 'pl_name': 'Planet b', 'pl_orbper': 3}], [
            {'tid': 123, 'toi': '1.01', 'pl_orbper': 3.05, 'tfopwg_disp': 'KP'}])
        self.assertEqual([r['label'] for r in rows[0]['references']], ['confirmed', 'catalog-conflict'])
        self.assertNotEqual(rows[0]['stratum'], 'confirmed-multiple')

    def test_split_is_stable_at_host_level_and_previous_pilot_is_development(self):
        refs = [{'tid': 123, 'toi': f'1.0{i}', 'pl_orbper': i, 'tfopwg_disp': 'CP'} for i in (1, 2)]
        a, b = corpus.make_hosts([], refs), corpus.make_hosts([], list(reversed(refs)))
        self.assertEqual(a[0]['partition'], b[0]['partition'])
        self.assertEqual(a[0]['stratum'], 'confirmed-multiple')
        for tic, _ in corpus.pilot.CASES:
            self.assertEqual(corpus.partition(tic), 'development')

    def test_fixed_selection_and_separate_validation(self):
        hosts = corpus.make_hosts([], [{'tid': i, 'toi': str(i), 'pl_orbper': 3, 'tfopwg_disp': 'CP'} for i in range(1, 100)])
        selected = corpus.select_hosts({'hosts': hosts}, 2)
        self.assertEqual(selected, corpus.select_hosts({'hosts': list(reversed(hosts))}, 2))
        self.assertEqual(len(selected), 4)
        self.assertEqual(len(corpus.select_hosts({'hosts': hosts}, 2, partitions='validation')), 2)

    def test_uncertain_references_are_not_automatically_in_test_selection(self):
        hosts = corpus.make_hosts([], [{'tid': 1, 'toi': '1.01', 'pl_orbper': 3, 'tfopwg_disp': 'PC'}])
        self.assertEqual(corpus.select_hosts({'hosts': hosts}, 2), [])
        self.assertEqual(len(corpus.select_hosts({'hosts': hosts}, 2, include_candidates=True)), 1)

    def test_absent_signal_and_outside_coverage_do_not_become_success(self):
        refs = [
            {'label': 'confirmed', 'in_scope_with_two_events': True, 'period_recovered': False, 'recovered': False, 'rank': None, 'group': None},
            {'label': 'confirmed', 'in_scope_with_two_events': False, 'period_recovered': False, 'recovered': False, 'rank': None, 'group': None},
            {'label': 'false-positive', 'in_scope_with_two_events': True, 'period_recovered': True, 'recovered': True, 'rank': 1, 'group': 'shortlist'}]
        counts = corpus.totals([{'partition': 'development', 'planets': refs}])
        self.assertEqual(counts['development/confirmed']['in_scope'], 1)
        self.assertEqual(counts['development/confirmed']['unmatched'], 1)
        self.assertEqual(counts['development/confirmed']['strict_recovery'], 0)
        self.assertEqual(counts['development/false-positive']['shortlist'], 1)

    def test_sector_selection_uses_pipeline_then_time_not_expected_ephemeris(self):
        from app.discovery import archive
        def row(sector, pipeline):
            return {'target_name': '123', 'sequence_number': sector, 'provenance_name': pipeline,
                    'dataURL': f'mast:TESS/product/test{sector}_lc.fits'}
        with patch.object(archive, 'observations', return_value={'data': [row(1, 'QLP'), row(7, 'SPOC'), row(4, 'SPOC')]}):
            sector, _ = corpus.select_sector('123')
        self.assertEqual(sector, 4)

    def test_ambiguous_joint_match_cannot_count_as_resolved_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, state in [('baseline', 'ambiguous'), ('experiment', 'refined')]:
                folder = root / name
                host = {'tic': '123', 'references': [{'pl_name': 'Planet', 'pl_orbper': 3.2, 'pl_tranmid': 2458000, 'pl_trandur': 2, 'source': 'NASA pscomppars'}]}
                corpus.pilot.write(folder / 'plan.json', {'identity': {'corpus_sha256': 'same'}, 'hosts': [host], 'search': {}})
                ref = {'name': 'Planet', 'label': 'confirmed', 'in_scope_with_two_events': True,
                       'period_recovered': False, 'recovered': False, 'rank': None, 'group': None}
                case = {'tic': '123', 'state': 'complete', 'sector': 1, 'partition': 'validation',
                        'planets': [ref], 'elapsed_seconds': 1, 'products': [{'sha256': 'same'}]}
                corpus.pilot.write(folder / 'report.json', {'cases': [case], 'states': {'complete': 1}})
                corpus.pilot.write(folder / 'tic-123/blind/result-123.json', {'followup': {'joint': {'signals': [
                    {'rank': 1, 'status': state, 'best': {'period_days': 3.2, 'epoch_btjd': 1000}}]}}})
            out = root / 'compare.json'
            corpus.comparison(argparse.Namespace(baseline=root / 'baseline', experiment=root / 'experiment', output=out))
            r = json.loads(out.read_text())
            self.assertEqual(r['baseline']['reference_counts']['validation/confirmed']['joint_refined_recovery'], 0)
            self.assertEqual(r['experiment']['reference_counts']['validation/confirmed']['joint_refined_recovery'], 1)
            self.assertTrue(r['pairs'][0]['same_scientific_inputs'])

    def test_resume_keeps_completed_and_interrupted_evidence_and_rejects_changed_settings(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ):
            root = Path(tmp)
            hosts = corpus.make_hosts([], [{'tid': i, 'toi': str(i), 'pl_orbper': 3, 'tfopwg_disp': 'CP'} for i in range(1, 30)])
            source = root / 'corpus.json'
            corpus.pilot.write(source, {'hosts': hosts})
            args = argparse.Namespace(corpus=source, output=root / 'run', resume=False, per_group=2,
                all=False, include_candidates=False, partition='development', trend_days=2,
                workers=1, max_cases=1, minutes=30, max_gib=2, timeout=1200)
            calls = []
            def execute(host, output, timeout, trend_days):
                calls.append(host['tic'])
                result = {'tic': host['tic'], 'partition': host['partition'], 'state': 'complete', 'planets': []}
                corpus.pilot.write(output / ('tic-' + host['tic']) / 'summary.json', result)
                return result
            with patch.object(corpus, 'execute', side_effect=execute):
                corpus.run(args)
                plan = corpus.read(args.output / 'plan.json')
                self.assertEqual(len(calls), 1)
                first = args.output / ('tic-' + calls[0]) / 'summary.json'
                snapshot = first.read_bytes()
                pending = next(h for h in plan['hosts'] if h['tic'] != calls[0])
                partial = args.output / ('tic-' + pending['tic']) / 'partial.txt'
                partial.parent.mkdir(); partial.write_text('Retain this interrupted scientific evidence')
                args.resume, args.max_cases = True, 32
                corpus.run(args)
                self.assertEqual(len(calls), 2)
                self.assertEqual(first.read_bytes(), snapshot)
                self.assertEqual(len(list(args.output.glob('interrupted-*/partial.txt'))), 1)
                self.assertEqual(corpus.read(args.output / 'report.json')['completed_cases'], 2)
                args.trend_days = .5
                with self.assertRaisesRegex(ValueError, 'changed'):
                    corpus.run(args)


if __name__ == '__main__':
    unittest.main()
