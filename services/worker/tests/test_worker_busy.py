import asyncio
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch


class BusyDatabaseTests(unittest.TestCase):
    def test_a_locked_ledger_is_temporarily_unavailable_not_a_server_error(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {'EXORELAY_WORK_ROOT': temporary + '/work', 'EXORELAY_DATA_ROOT': temporary + '/data'}):
            from app import main
            request = SimpleNamespace(method='POST', url=SimpleNamespace(path='/asteroids/a/computers/b/poll'))
            response = asyncio.run(main.busy_database(request, sqlite3.OperationalError('database is locked')))
            self.assertEqual((response.status_code, response.headers['Retry-After']), (503, '5'))
            with self.assertRaises(sqlite3.OperationalError):
                asyncio.run(main.busy_database(request, sqlite3.OperationalError('no such table: jobs')))


if __name__ == '__main__':
    unittest.main()
