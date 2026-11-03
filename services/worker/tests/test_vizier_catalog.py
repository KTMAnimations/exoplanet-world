import csv
import io
import unittest
from unittest.mock import patch

from app.discovery import vizier_catalog as catalog
from app.discovery.archive import ArchiveError


class VizierCatalogTests(unittest.TestCase):
    table = 'J/ApJS/258/16/tess-ebs'
    columns = ['TIC', 'BJD0', 'Per']
    tsv = b'#Name: J/ApJS/258/16/tess-ebs\nTIC\tBJD0\tPer\n \td\td\n----------\t-----------\t-----------\n0012345678\t 1544.123456\t 2.3456789\n'

    def test_outage_uses_official_mirror_with_same_columns_and_numeric_precision(self):
        with patch.object(catalog.archive, 'request_bytes', side_effect=[ArchiveError('timeout'), self.tsv]) as fetch:
            data = catalog.table_csv('SELECT fixture', self.table, self.columns)
        self.assertEqual(list(csv.DictReader(io.StringIO(data.decode()))),
                         [{'TIC': '0012345678', 'BJD0': '1544.123456', 'Per': '2.3456789'}])
        self.assertEqual(fetch.call_args.args[0], catalog.MIRROR)
        self.assertEqual(fetch.call_args.kwargs['params']['-source'], self.table)
        self.assertEqual(fetch.call_args.kwargs['params']['-out.max'], catalog.LIMIT)

    def test_healthy_primary_does_not_fetch_mirror(self):
        with patch.object(catalog.archive, 'request_bytes', return_value=b'TIC,BJD0,Per\n1,2,3\n') as fetch:
            self.assertEqual(catalog.table_csv('SELECT fixture', self.table, self.columns), b'TIC,BJD0,Per\n1,2,3\n')
        fetch.assert_called_once()

    def test_errors_changed_schema_and_truncated_tables_never_count_as_checked(self):
        for content in [b'<html>unavailable</html>', self.tsv.replace(b'BJD0', b'epoch'),
                        self.tsv + b'#INFO QUERY_STATUS=OVERFLOW\n', self.tsv.replace(b'2.3456789', b'2\t3'),
                        self.tsv[:self.tsv.index(b'0012345678')]]:
            with self.subTest(content=content), self.assertRaises(ArchiveError):
                catalog.mirror_csv(content, self.table, self.columns)
        with patch.object(catalog, 'LIMIT', 1), self.assertRaises(ArchiveError):
            catalog.mirror_csv(self.tsv, self.table, self.columns)

    def test_both_services_failing_reports_failure(self):
        with patch.object(catalog.archive, 'request_bytes', side_effect=ArchiveError('unavailable')), self.assertRaises(ArchiveError):
            catalog.table_csv('SELECT fixture', self.table, self.columns)
