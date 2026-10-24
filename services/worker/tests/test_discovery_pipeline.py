import unittest
from unittest.mock import patch

import numpy as np

from app.discovery import pipeline


def curves():
    return [dict(time=np.arange(0., 10., .02) + start,
                 sector=np.full(500, sector)) for sector, start in ((1, 0.), (2, 30.), (3, 700.))]


OPTIONS = {'period_min': .5, 'period_max': 15., 'trend_days': 2., 'mask_known': False}


class CampaignPipeline(unittest.TestCase):
    def test_reference_is_preserved_and_extractions_never_mixed(self):
        batches = []
        def group(curves, known, options, **kwargs):
            labels = [int(c['sector'][0]) for c in curves]
            batches.append(labels)
            yield 'original', {'candidates': [], 'state': 'complete'}, None
            yield 'failed-supplement', None, 'deliberate failure'
        source_a, source_b = curves(), curves()
        with patch.object(pipeline, 'reference_search', return_value={'candidates': [{'rank': 1}]}), \
                patch.object(pipeline, 'iter_group', side_effect=group):
            records = list(pipeline.iter_search({'A': source_a, 'B': source_b}, {}, OPTIONS,
                           reference_extraction='A', reference_sectors=[2], profiles=['original']))
        self.assertEqual(records[0]['kind'], 'plan')
        self.assertEqual(records[1]['result']['candidates'], [{'rank': 1}])
        self.assertEqual(records[1]['sectors'], [2])
        self.assertTrue(any(r['state'] == 'failed' for r in records[1:]))
        self.assertEqual({r['extraction'] for r in records[2:]}, {'A', 'B'})
        self.assertTrue(all(len(b) == len(set(b)) for b in batches))
        self.assertEqual(sorted(batches[:6]), [[1], [1], [2], [2], [3], [3]])

    def test_verified_reference_resume_does_not_repeat_search(self):
        def restored(source, group, profiles):
            return {'baseline-reference': {'candidates': []}} if group['key'] == 'reference' else {}
        with patch.object(pipeline, 'reference_search', side_effect=AssertionError('must not rerun')):
            iterator = pipeline.iter_search({'A': curves()}, {}, OPTIONS, reference_extraction='A',
                                            reference_sectors=[1], restored=restored)
            next(iterator)
            self.assertEqual(next(iterator)['state'], 'complete')
            iterator.close()

    def test_missing_reference_inputs_are_not_silently_substituted(self):
        with self.assertRaisesRegex(ValueError, 'reference observations'):
            list(pipeline.iter_search({'A': curves()}, {}, OPTIONS, reference_extraction='A', reference_sectors=[99]))

    def test_coverage_priority_changes_only_order_and_keeps_partial_resume(self):
        def group(selected, known, options, **kwargs):
            sectors = [int(c['sector'][0]) for c in selected]
            yield 'original', {'sectors': sectors}, None
        orders = {}
        with patch.object(pipeline, 'reference_search', return_value={'candidates': []}), \
                patch.object(pipeline, 'iter_group', side_effect=group):
            for order in ('individual-first', 'coverage-first'):
                orders[order] = list(pipeline.iter_search({'A': curves(), 'B': curves()}, {}, OPTIONS,
                    reference_extraction='A', reference_sectors=[1], profiles=['original'], execution_order=order))
        old, new = orders.values()
        self.assertEqual(old[:2], new[:2])
        self.assertEqual(len(old[2]['sectors']), 1)
        self.assertGreater(len(new[2]['sectors']), 1)
        identity = lambda r: (r['extraction'], r['group'], r.get('profile', ''))
        self.assertEqual(sorted(old[2:], key=identity), sorted(new[2:], key=identity))
        # A resumed combined result still reaches the same restored callback;
        # scheduling cannot manufacture completion or omit individual sectors.
        resumed = []
        def restored(source, group, profiles):
            resumed.append((source, group['key']))
            return {}
        with patch.object(pipeline, 'reference_search', return_value={'candidates': []}), \
                patch.object(pipeline, 'iter_group', side_effect=group):
            list(pipeline.iter_search({'A': curves()}, {}, OPTIONS, reference_extraction='A',
                reference_sectors=[1], profiles=['original'], execution_order='coverage-first', restored=restored))
        self.assertEqual(set(resumed), {('A', r['group']) for r in new[1:] if r['extraction']=='A'})

    def test_round_robin_visits_every_campaign_before_next_profile(self):
        profiles = ['original', 'fixed-biweight-quarter-day', 'fixed-sho']
        def group(selected, known, options, **kwargs):
            sectors = [int(c['sector'][0]) for c in selected]
            for profile in kwargs['profiles']:
                yield profile, {'sectors': sectors, 'profile': profile}, None
        orders = {}
        with patch.object(pipeline, 'reference_search', return_value={'candidates': []}), \
                patch.object(pipeline, 'iter_group', side_effect=group):
            for order in ('individual-first', 'round-robin'):
                orders[order] = list(pipeline.iter_search({'A': curves(), 'B': curves()}, {}, OPTIONS,
                    reference_extraction='A', reference_sectors=[1], profiles=profiles, execution_order=order))
        old, new = orders.values()
        identity = lambda r: (r['extraction'], r['group'], r.get('profile', ''))
        self.assertEqual(old[:2], new[:2])
        self.assertEqual(sorted(old[2:], key=identity), sorted(new[2:], key=identity))
        count = len({identity(r)[:2] for r in new[2:]})
        self.assertEqual([r['profile'] for r in new[2:]], [p for p in profiles for _ in range(count)])

    def test_round_robin_failure_does_not_starve_another_group_or_lose_seed_order(self):
        completed = {}
        def group(selected, known, options, **kwargs):
            key = tuple(int(c['sector'][0]) for c in selected)
            yield 'original', None, 'deliberate failure'
            seed = {'sectors': key}
            yield 'fixed-biweight-quarter-day', seed, None
            self.assertEqual(seed['sectors'], key)
            yield 'fixed-sho', {'seed': seed}, None
        def restored(source, group, profiles):
            completed[(source, group['key'])] = list(profiles)
            return {}
        with patch.object(pipeline, 'reference_search', return_value={'candidates': []}), \
                patch.object(pipeline, 'iter_group', side_effect=group):
            records = list(pipeline.iter_search({'A': curves()}, {}, OPTIONS,
                reference_extraction='A', reference_sectors=[1],
                profiles=['original', 'fixed-biweight-quarter-day', 'fixed-sho'],
                execution_order='round-robin', restored=restored))
        failed = [r for r in records[2:] if r['state'] == 'failed']
        sho = [r for r in records[2:] if r.get('profile') == 'fixed-sho']
        self.assertEqual(len(failed), len(sho))
        self.assertTrue(all(tuple(r['sectors']) == r['result']['seed']['sectors'] for r in sho))
        self.assertEqual(set(completed), {('A', r['group']) for r in records[1:]})


if __name__ == '__main__':
    unittest.main()
