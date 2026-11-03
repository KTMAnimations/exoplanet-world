"""The candidate inbox filters personal decisions before paging shared evidence."""
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.discovery import ledger, survey
from app.discovery.archive import atomic_json, root


class DiscoveryPipelineTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.env = patch.dict('os.environ', {'EXOPLANET_WORLD_WORK_ROOT': self.folder.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        catalogs = patch('app.discovery.reported_signals.snapshot', return_value={'rows': [], 'checks': [], 'complete': True})
        catalogs.start(); self.addCleanup(catalogs.stop)
        self.owner, self.other = str(uuid4()), str(uuid4())

    def entry(self, tic='123', signals=None):
        job = str(uuid4())
        path = root() / 'shared' / 'entries' / f'{job}.json'
        atomic_json(path, {'job_id': job, 'tic': tic, 'sector': 1, 'state': 'complete', 'completed_at': 1,
            'signals': signals or [{'tic': tic, 'rank': 1, 'status': 'review', 'flux_status': 'clear', 'catalog_status': 'checked'}]})
        return job, path

    def decide(self, job, disposition):
        atomic_json(root() / 'surveys' / self.owner / 'reviews' / f'{job}.json', {'123:1': {'disposition': disposition}})

    def test_status_reads_during_a_concurrent_progress_write(self):
        self.entry()
        with ledger.connection() as writer:
            writer.execute('BEGIN IMMEDIATE')
            writer.execute("INSERT OR REPLACE INTO meta VALUES('read-test','pending')")
            self.assertEqual(survey.status(self.owner, view='pending')['pending_count'], 1)

    def test_saved_decisions_leave_pending_but_preserve_evidence_and_other_accounts(self):
        job, path = self.entry()
        original = path.read_bytes()
        self.assertEqual(ledger.entry_page(self.owner, view='pending')['pending_count'], 1)
        for disposition, group in [('follow-up', 'shortlist'), ('rejected', 'screened'), ('known', 'reported')]:
            self.decide(job, disposition)
            mine = ledger.entry_page(self.owner, view='pending')
            self.assertEqual((mine['matching'], mine['pending_count'], mine['paths']), (0, 0, []))
            self.assertEqual(mine['counts'][group], 1)
            self.assertEqual(ledger.entry_page(self.other, view='pending')['pending_count'], 1)
            self.assertEqual(path.read_bytes(), original)
        self.decide(job, 'unreviewed')
        self.assertEqual(ledger.entry_page(self.owner, view='pending')['paths'], [path])

    def test_reviewed_first_pages_cannot_bury_older_unreviewed_signals(self):
        _, oldest = self.entry()
        for _ in range(35):
            job, _ = self.entry()
            self.decide(job, 'follow-up')
        pending = ledger.entry_page(self.owner, view='pending')
        self.assertEqual(pending['paths'], [oldest])
        self.assertEqual((pending['matching'], pending['pending_count']), (1, 1))
        self.assertEqual(ledger.entry_page(self.other, view='pending')['pending_count'], 36)
        self.assertEqual(len(ledger.entry_page(self.other, view='pending')['paths']), 30)
        self.assertEqual(len(ledger.entry_page(self.other, page=2, view='pending')['paths']), 6)

    def test_counts_are_signals_and_incomplete_checks_do_not_enter_the_inbox(self):
        self.entry(signals=[{'tic': '123', 'rank': 1, 'status': 'review', 'flux_status': 'clear', 'catalog_status': 'checked'},
            {'tic': '123', 'rank': 2, 'status': 'review', 'flux_status': 'clear', 'catalog_status': 'checked'},
            {'tic': '123', 'rank': 3, 'status': 'review', 'flux_status': 'clear', 'catalog_status': 'unavailable'}])
        pending = ledger.entry_page(self.owner, view='pending')
        self.assertEqual((pending['matching'], pending['pending_count']), (1, 2))
        self.assertEqual(pending['counts']['incomplete'], 1)

    def test_a_new_signal_on_a_known_host_survives_but_the_reported_period_does_not(self):
        _, original = self.entry(signals=[{'tic': '123', 'rank': 1, 'period_days': 10., 'status': 'review', 'flux_status': 'clear', 'catalog_status': 'checked'},
            {'tic': '123', 'rank': 2, 'period_days': 17.37, 'status': 'review', 'flux_status': 'clear', 'catalog_status': 'checked'}])
        data = {'rows': [{'tic': '123', 'period': 10., 'source': 'TOI', 'name': 'TOI 1.01'}], 'complete': True}
        with patch('app.discovery.reported_signals.snapshot', return_value=data):
            page = ledger.entry_page(self.owner, view='pending')
            response = survey.status(self.owner, view='pending')
        self.assertEqual((page['matching'], page['pending_count']), (1, 1))
        self.assertEqual(page['paths'], [original])
        self.assertEqual([signal['rank'] for signal in response['entries'][0]['signals']], [2])


if __name__ == '__main__':
    unittest.main()
