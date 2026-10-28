"""The actual journal release must preserve identities, timing and FP labels."""
import hashlib
from pathlib import Path
import unittest
from unittest.mock import patch

from app.discovery import novelty
from app.discovery.archive import ArchiveError

FIXTURES = Path(__file__).parent / 'fixtures' / 'leo-publication'


class LeoPublicationTests(unittest.TestCase):
    def setUp(self):
        self.transits = (FIXTURES / 'ajae070at2_mrt.txt').read_bytes()
        self.labels = (FIXTURES / 'ajae070at4_mrt.txt').read_bytes()

    def test_real_publisher_rows_preserve_timing_and_false_positive_dispositions(self):
        rows = novelty.parse_leo_publisher(self.transits, self.labels)
        self.assertEqual(len(rows), 172)
        first = next(r for r in rows if r['tic'] == '4487172')
        self.assertEqual(first['period'], 24.12953)
        self.assertEqual(first['epoch'], 2458853.315)
        self.assertEqual(first['period_error_days'], .0004)
        self.assertEqual(first['epoch_error_days'], .014)
        self.assertEqual(first['time_reference'], 'BJD_unspecified')
        false_positive = next(r for r in rows if r['tic'] == '23863106')
        self.assertEqual(false_positive['disposition'], 'FP')
        self.assertEqual(next(r for r in rows if r['tic'] == '19028197')['disposition'], 'KP')

    def test_truncation_and_wrong_candidate_join_are_rejected(self):
        with self.assertRaises((ArchiveError, ValueError)):
            novelty.parse_leo_publisher(self.transits.rsplit(b'\n', 4)[0], self.labels)
        with self.assertRaises(ArchiveError):
            novelty.parse_leo_publisher(self.transits, self.labels.replace(b'  4487172 ', b'999999999 '))

    def test_publisher_success_avoids_cds_and_records_raw_hashes(self):
        with patch('app.discovery.archive.request_bytes', side_effect=[self.transits, self.labels]) as fetch:
            result = novelty.load_leo_publication(lambda b: hashlib.sha256(b).hexdigest())
        self.assertEqual(fetch.call_count, 2)
        self.assertTrue(all('content.cld.iop.org' in c.args[0] for c in fetch.call_args_list))
        self.assertEqual(len(result['rows']), 172)
        self.assertEqual(result['file_sha256']['ajae070at2_mrt.txt'], hashlib.sha256(self.transits).hexdigest())

    def test_failure_of_both_origins_remains_unavailable(self):
        with patch('app.discovery.archive.request_bytes', side_effect=ArchiveError('service unavailable')):
            with self.assertRaises(ArchiveError):
                novelty.load_leo_publication(lambda b: hashlib.sha256(b).hexdigest())


if __name__ == '__main__':
    unittest.main()
