import hashlib
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app.lco import Archive, frame_record, group_runs, query
from app.lco_recent import RecentTargets, sequence_key
from test_lco import raw_frame


class CachedSearchTests(unittest.TestCase):
    def test_persistent_search_filters_saved_datasets_without_starting_archive_work(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'index.json'
            index = RecentTargets(path)
            index._load()
            search = query('HAT-P-32', '2020-11-13', '2020-11-13', '123', camera='kb92', filter='V', site='elp', telescope_id='0m4a')
            frames = [frame_record(raw_frame(i), search) for i in range(1, 8)]
            run = group_runs(frames)[0]
            index.sequences[sequence_key(search)] = dict(query=search, checked=time.time(), retry_after=0, runs=[run], excluded=0, latest=run['end'])
            # An unfinished sequence and an expired refresh deadline must not
            # turn a search into upstream work, even after loading from disk.
            pending = {**search, 'request_id':'124'}
            index.sequences[sequence_key(pending)] = dict(query=pending, checked=0, retry_after=0, runs=None, excluded=0, latest='')
            index._save()
            with patch('app.lco_recent.Thread', side_effect=AssertionError('Search started a refresh')), \
                 patch('app.lco.api_json', side_effect=AssertionError('Search called LCO')):
                for saved in (index, RecentTargets(path)):
                    for name in ('HAT-P-32', 'HAT-P-32 b', 'hatp32', 'HAT'):
                        result = saved.search(target=name, start='', end='')
                        self.assertEqual([item['id'] for item in result['runs']], [run['id']])
                        self.assertTrue(result['cached'])
                        self.assertNotIn('filename', str(result))
                    self.assertEqual(saved.search(target='WASP-999', start='', end='')['runs'], [])
                    self.assertEqual(saved.search(target='HAT-P-32', start='2021-01-01', end='')['runs'], [])
                    self.assertEqual(saved.search(target='HAT-P-32', start='', end='', camera='other')['runs'], [])
                    self.assertEqual(saved.search(target='HAT-P-32', start='', end='', request_id='124')['runs'], [])
                key = sequence_key(search)
                index.sequences[key]['runs'] = [{**run,'id':hashlib.sha256(str(i).encode()).hexdigest()} for i in range(51)]
                first = index.search(target='HAT-P-32', start='', end='', page='0')
                second = index.search(**first['next_query'])
                self.assertEqual((len(first['runs']),len(second['runs'])),(50,1))
                self.assertFalse(set(item['id'] for item in first['runs']) & set(item['id'] for item in second['runs']))
                self.assertEqual(second['previous_query']['page'],'0')
                self.assertFalse(second['truncated'])

    def test_last_live_result_can_be_read_after_its_refresh_deadline_without_network(self):
        archive = Archive(remember=False)
        search = dict(target='HAT-P-32',page='0',grouping='night')
        with patch('app.lco.api_json', return_value={'results':[raw_frame(i) for i in range(1,8)], 'next':None}):
            initial = archive.listing(**search)
        for key, (_, result) in archive.cache.items():
            archive.cache[key] = (0,result)
        with patch('app.lco.api_json', side_effect=AssertionError('Cached read called LCO')):
            self.assertEqual(archive.cached_listing(**search)['runs'], initial['runs'])
            self.assertIsNone(archive.cached_listing(target='WASP-99'))

    def test_explicit_live_refresh_bypasses_the_short_search_cache(self):
        archive = Archive(remember=False)
        payload = {'results':[raw_frame(i) for i in range(1,8)], 'next':None}
        with patch('app.lco.api_json', return_value=payload) as source:
            archive.listing('HAT-P-32')
            archive.listing('HAT-P-32')
            self.assertEqual(source.call_count,1)
            archive.listing('HAT-P-32', refresh=True)
            self.assertEqual(source.call_count,2)
