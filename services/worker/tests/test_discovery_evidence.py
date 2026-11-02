import copy
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch
import zipfile

import numpy as np

from app.discovery import archive, cadence, evidence


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'EXORELAY_WORK_ROOT': self.tmp.name})
        self.env.start()
        self.directory = Path(self.tmp.name) / 'job'
        self.directory.mkdir()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_lossless_roundtrip_export_and_integrity(self):
        rows = np.array([[1.123456789012345, np.nan, -0.0], [2., 1e-16, np.inf]])
        info = cadence.write_curve(self.directory, '123', ['time_btjd', 'flux', 'other'], rows)
        data = cadence.read_curve(self.directory, '123')
        for index, name in enumerate(data.dtype.names):
            np.testing.assert_array_equal(data[name], rows[:, index])
        with np.printoptions(precision=2, legacy='1.13'):
            text = cadence.csv_bytes(self.directory / 'curve-123.npz')
        export = self.directory / 'export.csv'
        export.write_bytes(text)
        restored = np.genfromtxt(export, delimiter=',', names=True)
        for name in data.dtype.names:
            np.testing.assert_array_equal(restored[name], data[name])
        self.assertEqual(info['rows'], 2)
        with (self.directory / 'curve-123.npz').open('ab') as stream:
            stream.write(b'corrupt')
        with self.assertRaisesRegex(ValueError, 'integrity'):
            cadence.read_curve(self.directory, '123')

    def test_legacy_csv_and_invalid_columns(self):
        (self.directory / 'curve-123.csv').write_text('time_btjd,flux\n1,1\n')
        self.assertTrue(cadence.curve_exists(self.directory, '123'))
        self.assertEqual(cadence.read_curve(self.directory, '123')['flux'].tolist(), [1.])
        with self.assertRaises(ValueError):
            cadence.write_curve(self.directory, '123', ['flux', 'flux'], [[1, 2]])

    def test_identical_lanes_share_bytes_but_keep_independent_manifests(self):
        rows = np.array([[1.123456789012345, -0.0], [2., np.nan]])
        primary = self.directory / 'curve-123.npz'
        enhanced = self.directory / 'curve-123-enhanced.npz'
        first = cadence.write_table(primary, ['time', 'flux'], rows, {'role': 'primary'})
        original_bytes, original_csv = primary.read_bytes(), cadence.csv_bytes(primary)
        second = cadence.write_table(enhanced, ['time', 'flux'], rows, {'role': 'enhanced'})
        self.assertTrue(primary.samefile(enhanced))
        self.assertEqual(enhanced.read_bytes(), original_bytes)
        self.assertEqual(cadence.csv_bytes(enhanced), original_csv)
        self.assertEqual(first['sha256'], second['sha256'])
        self.assertEqual(first['metadata'], {'role': 'primary'})
        self.assertEqual(second['metadata'], {'role': 'enhanced'})
        # A later atomic rewrite must not modify the other saved lane.
        cadence.write_table(enhanced, ['time', 'flux'], rows + 1)
        self.assertFalse(primary.samefile(enhanced))
        self.assertEqual(primary.read_bytes(), original_bytes)
        self.assertEqual(cadence.csv_bytes(primary), original_csv)

    def test_distinct_float_bits_and_columns_never_share_storage(self):
        primary = self.directory / 'curve-123.npz'
        baseline = self.directory / 'curve-123-baseline.npz'
        cadence.write_table(primary, ['flux'], [[-0.0]])
        for columns, rows in [(['flux'], [[0.0]]), (['other'], [[-0.0]])]:
            with self.subTest(columns=columns, rows=rows):
                cadence.write_table(baseline, columns, rows)
                self.assertFalse(primary.samefile(baseline))
                self.assertTrue(np.signbit(cadence.read_table(primary)['flux'][0]))

    def test_unsupported_links_retain_valid_full_copies(self):
        primary = self.directory / 'curve-123.npz'
        enhanced = self.directory / 'curve-123-enhanced.npz'
        cadence.write_table(primary, ['flux'], [[1.]])
        for error in (OSError('Unsupported filesystem'), NotImplementedError('Browser filesystem')):
            with self.subTest(error=type(error).__name__), patch.object(cadence.os, 'link', side_effect=error):
                saved = cadence.write_table(enhanced, ['flux'], [[1.]])
                self.assertFalse(primary.samefile(enhanced))
                self.assertEqual(primary.read_bytes(), enhanced.read_bytes())
                self.assertEqual(saved['sha256'], hashlib.sha256(enhanced.read_bytes()).hexdigest())
                self.assertEqual(cadence.read_table(enhanced)['flux'].tolist(), [1.])
        self.assertEqual(list(self.directory.glob('.cadence-link-*')), [])

    def test_changed_sibling_cannot_replace_good_evidence(self):
        primary = self.directory / 'curve-123.npz'
        enhanced = self.directory / 'curve-123-enhanced.npz'
        cadence.write_table(primary, ['flux'], [[1.]])
        enhanced.write_bytes(primary.read_bytes())
        original = enhanced.read_bytes()
        link = os.link
        def changed_before_link(source, destination, **kwargs):
            replacement = self.directory / 'replacement'
            replacement.write_bytes(b'different data')
            replacement.replace(source)
            return link(source, destination, **kwargs)
        with patch.object(cadence.os, 'link', side_effect=changed_before_link):
            cadence.share_identical_table(enhanced)
        self.assertEqual(enhanced.read_bytes(), original)
        self.assertFalse(primary.samefile(enhanced))
        self.assertEqual(list(self.directory.glob('.cadence-link-*')), [])

    def test_source_bundles_shared_verified_and_exportable(self):
        a, b = {}, {}
        other = self.directory / 'other'
        other.mkdir()
        evidence.snapshot_source(self.directory, a)
        evidence.snapshot_source(other, b)
        self.assertEqual(a['source_bundle'], b['source_bundle'])
        self.assertEqual(len(list((archive.root() / 'artifacts' / 'source').iterdir())), 1)
        files = dict((name, path) for path, name in evidence.bundle_files(self.directory))
        self.assertIn('source/app/discovery/science.py', files)
        self.assertIn('source/app/discovery/covariance/frozen_policy.json', files)
        self.assertIn('source/app/discovery/covariance/precision.py', files)
        self.assertFalse((self.directory / 'source').exists())
        path = files['source/app/discovery/science.py']
        path.write_text('corrupt')
        with self.assertRaisesRegex(ValueError, 'integrity'):
            evidence.bundle_files(other)

    def test_source_snapshots_share_one_copy_and_never_write_shared_bytes(self):
        first, second = self.directory / 'a.py', Path(self.tmp.name) / 'other.py'
        evidence.share_source_file(b'version 1\n', first)
        evidence.share_source_file(b'version 1\n', second)
        self.assertTrue(first.samefile(second))
        evidence.share_source_file(b'version 2\n', second)
        self.assertEqual(first.read_bytes(), b'version 1\n')
        self.assertEqual(second.read_bytes(), b'version 2\n')
        digest = hashlib.sha256(b'version 1\n').hexdigest()
        stored = archive.root() / 'artifacts' / 'source-files' / f'{digest}.py'
        stored.unlink()
        stored.write_bytes(b'corrupt')
        third = self.directory / 'c.py'
        evidence.share_source_file(b'version 1\n', third)
        self.assertEqual(third.read_bytes(), b'version 1\n')
        self.assertFalse(third.samefile(stored))
        with patch.object(evidence.os, 'link', side_effect=OSError('Too many links')):
            evidence.share_source_file(b'version 3\n', first)
        self.assertEqual(first.read_bytes(), b'version 3\n')
        self.assertEqual(list(self.directory.glob('.source-link-*')), [])

    def test_finished_jobs_link_copied_sources_and_running_jobs_are_left(self):
        jobs = archive.root() / 'shared' / 'jobs'
        for job, state in (('done', 'complete'), ('private', 'complete'), ('running', 'running')):
            directory = jobs / job if job != 'private' else archive.root() / 'jobs' / 'owner' / job
            code = directory / 'investigation-source' / 'app' / 'discovery'
            code.mkdir(parents=True)
            archive.atomic_json(directory / 'job.json', {'state': state})
            (code / 'science.py').write_bytes(b'same\n')
        self.assertEqual(evidence.share_job_sources(), 2)
        science = lambda directory: directory / 'investigation-source' / 'app' / 'discovery' / 'science.py'
        done, private, running = science(jobs / 'done'), science(archive.root() / 'jobs' / 'owner' / 'private'), science(jobs / 'running')
        self.assertTrue(done.samefile(private))
        self.assertEqual(running.stat().st_nlink, 1)
        self.assertEqual(done.read_bytes(), b'same\n')
        self.assertEqual(evidence.share_job_sources(), 2)

    def test_product_versions_do_not_share_completion_identity(self):
        product = {'dataURL': 'mast:HLSP/qlp/hlsp_qlp_tess_ffi_s0001-1_tess_v01_llc.fits',
                   'target_name': '123', 'sequence_number': 1, 'provenance_name': 'QLP', 'obsid': 1}
        changed = {**product, 'dataURL': product['dataURL'].replace('_v01_', '_v02_')}
        self.assertNotEqual(archive.product_identity(product), archive.product_identity(changed))
        self.assertEqual(archive.select_manifest_products([product, changed], '123', [1]), [changed])

    def test_pooled_session_and_fixed_cloud_origin(self):
        from app.discovery.network import session, public_cloud_url
        self.assertIs(session(), session())
        self.assertIsNone(public_cloud_url('http://localhost/private'))
        self.assertIsNone(public_cloud_url('mast:TESS/product/../../private'))
        uri = 'mast:TESS/product/tess2018206045859-s0001-0000000261136679-0120-s_lc.fits'
        self.assertEqual(public_cloud_url(uri), 'https://stpubdata.s3.amazonaws.com/tess/public/tid/s0001/0000/0002/6113/6679/' + uri.rsplit('/', 1)[1])
        hlsp = 'qlp/s0001/0000/0000/2426/6547/hlsp_qlp_tess_ffi_s0001-0000000024266547_tess_v01_llc.fits'
        self.assertEqual(public_cloud_url('mast:HLSP/' + hlsp), 'https://stpubdata.s3.amazonaws.com/mast/hlsp/' + hlsp)
        spoc = 'tess-spoc/s0001/target/0000/0000/2469/6118/hlsp_tess-spoc_tess_phot_0000000024696118-s0001_tess_v1_lc.fits'
        self.assertEqual(public_cloud_url('mast:HLSP/' + spoc), 'https://stpubdata.s3.amazonaws.com/mast/hlsp/' + spoc)
        self.assertIsNone(public_cloud_url('mast:HLSP/qlp/../../private'))
        self.assertIsNone(public_cloud_url('mast:HLSP/' + hlsp + '?redirect=http://localhost'))

    def test_prefetch_pool_reuses_connections_across_jobs_and_preserves_order(self):
        pool = archive._prefetch_pool(os.getpid(), 2)
        self.assertIs(pool, archive._prefetch_pool(os.getpid(), 2))
        with patch.object(archive, 'download_product', side_effect=lambda item: item['uri']):
            self.assertEqual(archive.prefetch_products([{'uri': 'first'}, {'uri': 'second'}]), ['first', 'second'])
            self.assertEqual(archive.prefetch_products([{'uri': 'third'}]), ['third'])

    def test_confirmed_catalog_is_shared_and_timing_provenance_retained(self):
        rows = [{'tic_id': 'TIC 123', 'pl_name': 'example b', 'pl_orbper': 3., 'pl_tranmid': 2457000.,
                 'pl_orbpererr1': .00001, 'pl_tranmiderr1': .001, 'pl_trandur': 2.}]
        with patch.object(archive, 'request_bytes', return_value=json.dumps(rows).encode()) as request:
            first = archive.confirmed_catalog()
            second = archive.confirmed_catalog()
        request.assert_called_once()
        self.assertEqual(first, second)
        self.assertEqual(first['rows'][0]['duration_hours'], 2.)
        self.assertEqual(first['rows'][0]['epoch_error_days'], .001)

    def test_catalog_absence_evidence_is_portable_and_verified(self):
        content = b'TIC,period\n123,3.0\n'
        digest = hashlib.sha256(content).hexdigest()
        raw = archive.root() / 'artifacts' / 'catalog-raw' / digest
        raw.parent.mkdir(parents=True)
        raw.write_bytes(content)
        snapshot = archive.preserve_catalog({'status': 'checked', 'rows': [], 'sha256': digest, 'url': 'https://example.org/catalog'})
        check = {key: value for key, value in snapshot.items() if key != 'rows'}
        files = evidence.catalog_files([{'known': {'checks': [check, check]}}])
        self.assertEqual(len(files), 2)
        self.assertTrue(any(name == f'catalogs/raw/{digest}' for _, name in files))
        raw.write_bytes(b'corruption')
        with self.assertRaisesRegex(ValueError, 'integrity'):
            evidence.catalog_files([check])

    def test_export_roundtrip_preserves_native_and_lane_cadences(self):
        from app.discovery.api import router
        from app.discovery.cadence import write_table
        from types import SimpleNamespace
        values = np.array([[1.123456789012345, .9999999999999999], [2., 1.]])
        cadence.write_curve(self.directory, '123', ['time_btjd', 'flux'], values)
        write_table(self.directory / 'curve-123-baseline.npz', ['time_btjd', 'flux'], values[:1])
        snapshot = archive.preserve_catalog({'status': 'checked', 'rows': [], 'url': 'https://example.org/catalog'})
        result = {'tic': '123', 'known': {'checks': [{k: v for k, v in snapshot.items() if k != 'rows'}]}}
        evidence.snapshot_source(self.directory, result)
        manager = SimpleNamespace(status=lambda owner, job: {'results': [result]}, directory=lambda owner, job: self.directory)
        route = next(route for route in router(manager, lambda: None).routes if route.path.endswith('/jobs/{job_id}/export'))
        response = route.endpoint(owner=uuid4(), job_id=uuid4())
        import asyncio
        async def consume():
            parts = [part async for part in response.body_iterator]
            await response.background()
            return b''.join(parts)
        body = asyncio.run(consume())
        self.assertEqual(int(response.headers['content-length']), len(body))
        with zipfile.ZipFile(io.BytesIO(body)) as exported:
            names = exported.namelist()
            self.assertEqual(len(names), len(set(names)))
            self.assertIn('curve-123-baseline.npz', names)
            self.assertIn('source/app/discovery/legacy_search.py', names)
            restored = np.genfromtxt(io.StringIO(exported.read('TIC-123.csv').decode()), delimiter=',', names=True)
            np.testing.assert_array_equal(restored['time_btjd'], values[:, 0])
            np.testing.assert_array_equal(restored['flux'], values[:, 1])
            self.assertTrue(any(name.startswith('catalogs/normalized/') for name in names))

    def test_streamed_export_closes_archive_on_client_disconnect(self):
        import asyncio
        from app.discovery.api import EvidenceResponse
        from starlette.requests import ClientDisconnect
        resource = tempfile.TemporaryFile(mode='w+b')
        response = EvidenceResponse(iter([b'first', b'second']), resource=resource)
        async def send(message):
            if message['type'] == 'http.response.body':
                raise OSError('client disconnected')
        async def receive():
            return {'type': 'http.disconnect'}
        with self.assertRaises(ClientDisconnect):
            asyncio.run(response({'type': 'http', 'asgi': {'spec_version': '2.4'}}, receive, send))
        self.assertTrue(resource.closed)

    def test_derived_stages_keep_source_evidence_and_do_not_mutate_parent(self):
        from app.discovery.process import inherit_evidence
        from app.discovery.manager import DiscoveryManager
        parent = self.directory / 'parent'
        parent.mkdir()
        for name in ('pixels-123-1-1.fits', 'gaia-123.csv', 'source-123.json', 'attribution-source-reference.json', 'validation-input.json', 'figure-123-1.png'):
            (parent / name).write_bytes(b'immutable')
        with patch.object(DiscoveryManager, 'directory', return_value=parent):
            inherit_evidence(self.directory, {'owner': str(uuid4()), 'parent_job': str(uuid4())})
        for path in parent.iterdir():
            if path.name.startswith(('gaia-', 'validation-', 'figure-')):
                self.assertNotEqual(path.stat().st_ino, (self.directory / path.name).stat().st_ino)
            else:
                self.assertEqual(path.stat().st_ino, (self.directory / path.name).stat().st_ino)
        (self.directory / 'gaia-123.csv').write_text('refreshed query')
        self.assertEqual((parent / 'gaia-123.csv').read_bytes(), b'immutable')
        archive.atomic_json(self.directory / 'source-123.json', {'new': True})
        self.assertEqual((parent / 'source-123.json').read_bytes(), b'immutable')

    def test_tce_truncation_is_explicit_and_raw_reports_are_exportable(self):
        observations = {'data': [{'provenance_name': 'SPOC', 'sequence_number': n, 'obsid': n} for n in range(1, 10)]}
        def products(service, parameters, **kwargs):
            n = parameters['obsid']
            return {'data': [{'productFilename': f'{n}_dvr.xml', 'dataURI': f'mast:TESS/product/{n}_dvr.xml'}]}
        xml = b'<dv ticId="123"><planetResults planetNumber="1"><allTransitsFit><modelParameter name="orbitalPeriodDays" value="3"/></allTransitsFit></planetResults></dv>'
        with patch.object(archive, 'observations', return_value=observations), patch.object(archive, 'mast', side_effect=products), patch.object(archive, 'request_bytes', return_value=xml) as fetch:
            signals, check = archive.tce_signals('123', list(range(1, 10)))
            again = archive.tce_signals('123', list(range(1, 10)))
        self.assertEqual(fetch.call_count, 8)
        self.assertEqual(check['status'], 'incomplete')
        self.assertEqual(check['reports'], 8)
        self.assertEqual(check['discovered_reports'], 9)
        self.assertEqual(len(check['omitted_reports']), 1)
        self.assertEqual(len(signals), 8)
        self.assertEqual(again, (signals, check))
        files = evidence.catalog_files([{'known': {'checks': [check]}}])
        self.assertEqual(len(files), 2)  # One normalized snapshot, one identical raw XML hash.

    def test_post_vetting_tce_stage_preserves_metrics_and_skips_screened_targets(self):
        from app.discovery.process import finish_tce_checks
        result = {'tic': '123', 'products': [{'sector': 1}], 'options': {'mask_known': False},
                  'known': {'signals': [], 'checks': []}, 'candidates': [{'rank': 1, 'period_days': 3.,
                  'epoch_btjd': 2., 'duration_hours': 2., 'vetting': {'status': 'concern', 'metrics': {'SNR': 4.}}}]}
        original = copy.deepcopy(result['candidates'][0]['vetting'])
        with patch('app.discovery.process.tce_signals') as lookup:
            finish_tce_checks(self.directory, result)
            lookup.assert_not_called()
        self.assertEqual(result['known']['checks'][-1]['status'], 'not_requested')
        self.assertEqual(original, result['candidates'][0]['vetting'])
        result['candidates'][0]['vetting']['status'] = 'passed'
        original = copy.deepcopy(result['candidates'][0]['vetting'])
        with patch('app.discovery.process.tce_signals', return_value=([], {'source': 'TCE (selected sectors)', 'status': 'checked'})) as lookup:
            finish_tce_checks(self.directory, result)
            lookup.assert_called_once_with('123', [1])
        self.assertEqual(original, result['candidates'][0]['vetting'])

    def test_evidence_stage_continues_other_targets_after_failure(self):
        from app.discovery.process import evidence_stage
        parent = self.directory / 'parent'
        parent.mkdir()
        for tic in ('123', '456'):
            (parent / f'result-{tic}.json').write_text(json.dumps({'tic': tic, 'candidates': [], 'source_checks': {'status': 'checked'}}))
        def source_checks(directory, result):
            if result['tic'] == '123':
                raise ValueError('fixture failure')
            result['source_checks'] = {'status': 'checked', 'fixture': True}
        with patch('app.discovery.process.inherit_evidence', return_value=parent), patch('app.discovery.pixels.run_source_checks', side_effect=source_checks), patch('app.discovery.evidence.snapshot_source'):
            evidence_stage(self.directory, {'operation': 'source', 'parent_job': str(uuid4())}, lambda *args: None)
        failed = json.loads((self.directory / 'result-123.json').read_text())
        succeeded = json.loads((self.directory / 'result-456.json').read_text())
        self.assertEqual(failed['source_checks']['status'], 'unavailable')
        self.assertTrue(succeeded['source_checks']['fixture'])
        self.assertEqual(json.loads((self.directory / 'outcome.json').read_text())['state'], 'complete')


class DeferredReportTests(EvidenceTests):
    def test_rendering_uses_saved_metrics_without_revetting(self):
        from app.discovery import reports
        time = np.linspace(1., 10., 500)
        raw = np.ones(500)
        raw[np.abs((time - 2. + 1.5) % 3. - 1.5) < .05] -= .01
        columns = ['time_btjd', 'raw_normalized', 'corrected_normalized', 'detrended_normalized', 'flux_error', 'sector', 'included_in_search']
        cadence.write_curve(self.directory, '123', columns, np.column_stack([time, raw, raw, raw, np.ones(500) * .001, np.ones(500), np.ones(500)]))
        result = {'tic': '123', 'star': {}, 'periodogram': [], 'candidates': [{'rank': 1, 'period_days': 3., 'epoch_btjd': 2.,
                  'epoch_bjd_tdb': 2457002., 'duration_hours': 2.4, 'vetting': {'status': 'not_evaluated', 'reason': 'saved'}}]}
        original = copy.deepcopy(result['candidates'][0]['vetting'])
        with patch.object(reports, 'vet_candidate', side_effect=AssertionError('Rendering must not change numerical checks')):
            reports.build_reports(self.directory, result, render=True, vet=False)
        self.assertEqual(original, result['candidates'][0]['vetting'])
        self.assertEqual(result['figure_state'], 'ready')
        self.assertTrue(result['candidates'][0]['figures'])


if __name__ == '__main__':
    unittest.main()
