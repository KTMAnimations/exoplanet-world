"""Platform-pinned batman versions may differ only when accepting new work."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from app.discovery import remote, remote_bundle, survey
from app.discovery.archive import atomic_json
from app.discovery.cadence import write_curve
from app.discovery.manager import DiscoveryManager, SHARED_OWNER
from app.discovery.remote_api import Poll


class RemoteProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': str(self.base / 'server')})
        self.env.start()
        self.owner, self.device = str(uuid4()), str(uuid4())
        self.manager = DiscoveryManager()
        self.manager._legacy_reused = True
        survey.control(self.manager, self.owner, 'start')
        remote.control(self.owner, self.device, True)
        self.server = remote_bundle.protocol()
        self.server['software']['batman-package'] = '2.5.2'
        self.client = deepcopy(self.server)
        self.client['software']['batman-package'] = '2.5.3'
        self.expected = patch.object(remote_bundle, 'protocol', return_value=self.server)
        self.expected.start()

    def tearDown(self):
        self.expected.stop()
        self.env.stop()
        self.temp.cleanup()

    def poll(self, protocol=None, platform='darwin', **extra):
        return remote.poll(self.manager, self.owner, self.device,
            Poll(protocol=self.client if protocol is None else protocol, platform=platform, name='Test Mac', **extra))

    def claim(self):
        self.manager.create(SHARED_OWNER, {'targets': ['123'], 'sectors': [1], 'source': 'auto',
            'period_min': .5, 'period_max': 15, 'trend_days': 2, 'mask_known': False, 'shared': True, 'survey': True})
        return self.poll()['assignment']

    def package(self, assignment, software=None):
        directory = self.base / 'client-job'
        directory.mkdir(exist_ok=True)
        job = assignment['job']
        result = {'tic': '123', 'candidates': [], 'known': {'checks': [], 'signals': []},
                  'software': self.client['software'] if software is None else software,
                  'options': {key: job[key] for key in ('period_min', 'period_max', 'trend_days', 'mask_known', 'source', 'sectors')}}
        write_curve(directory, '123', ['time', 'flux', 'flux_err'], [[1., 1., .01], [2., .99, .01]])
        atomic_json(directory / 'result-123.json', result)
        atomic_json(directory / 'outcome.json', {'state': 'complete', 'errors': {}})
        archive = self.base / 'result.zip'
        checksum = remote_bundle.export_bundle(directory, archive, assignment)
        return archive, checksum

    def test_only_documented_os_pins_are_compatible(self):
        for platform, version, expected in (('darwin', '2.5.3', True), ('darwin', '2.5.2', False),
                ('linux', '2.5.2', True), ('linux', '2.5.3', True), ('linux', '2.5.4', False),
                ('darwin', '2.5.1', False), ('win32', '2.5.3', False)):
            with self.subTest(platform=platform, version=version):
                candidate = deepcopy(self.client)
                candidate['software']['batman-package'] = version
                self.assertEqual(remote_bundle.compatible_protocol(candidate, platform), expected)
        self.server['software']['batman-package'] = '2.5.4'
        self.assertFalse(remote_bundle.compatible_protocol(self.client, 'darwin'))

    def test_all_other_protocol_fields_and_packages_remain_exact(self):
        changes = [{'schema': 2}, {'schema': True}, {'source_sha256': '0'*64},
                   {'science_version': 'different'}, {'extra': 'unapproved'}]
        for change in changes:
            with self.subTest(change=change):
                self.assertFalse(remote_bundle.compatible_protocol({**self.client, **change}, 'darwin'))
        for package in remote_bundle.PACKAGES:
            if package == 'batman-package': continue
            candidate = deepcopy(self.client)
            candidate['software'][package] = 'different'
            with self.subTest(package=package):
                self.assertFalse(remote_bundle.compatible_protocol(candidate, 'darwin'))
        candidate = deepcopy(self.client)
        candidate['software']['extra-package'] = '1'
        self.assertFalse(remote_bundle.compatible_protocol(candidate, 'darwin'))

    def test_malformed_or_missing_software_is_rejected_without_raising(self):
        for software in (None, [], '2.5.3', {}, {'batman-package': '2.5.3'}, {'batman-package': []}):
            with self.subTest(software=software):
                self.assertFalse(remote_bundle.compatible_protocol({**self.client, 'software': software}, 'darwin'))
        self.assertFalse(remote_bundle.compatible_protocol({}, 'darwin'))
        self.assertFalse(remote_bundle.compatible_protocol(None, 'darwin'))

    def test_assignment_and_upload_retain_actual_client_provenance(self):
        assignment = self.claim()
        self.assertIsNotNone(assignment)
        self.assertEqual(assignment['protocol'], self.client)
        self.assertFalse(remote.read_device(self.owner, self.device)['update_required'])
        stored = self.manager.read(SHARED_OWNER, assignment['job']['id'])
        self.assertEqual(stored['remote_execution']['protocol']['software']['batman-package'], '2.5.3')
        archive, checksum = self.package(assignment)
        with zipfile.ZipFile(archive) as package:
            self.assertEqual(json.loads(package.read('manifest.json'))['protocol'], self.client)
        self.assertTrue(remote.accept(self.manager, self.owner, self.device, assignment['job']['id'],
                                     assignment['attempt'], archive, checksum)['accepted'])
        final = self.manager.status(self.owner, assignment['job']['id'])
        self.assertEqual(final['execution']['protocol'], self.client)
        self.assertEqual(final['results'][0]['software'], self.client['software'])

    def test_already_assigned_heartbeat_still_requires_exact_client_protocol(self):
        assignment = self.claim()
        self.assertTrue(self.poll(job=assignment['job']['id'], attempt=assignment['attempt'])['run'])
        # Linux 2.5.2 is valid for new work, but cannot replace this attempt's 2.5.3.
        response = self.poll(protocol=self.server, platform='linux', job=assignment['job']['id'], attempt=assignment['attempt'])
        self.assertIsNone(response['assignment'])
        self.assertFalse(response['run'])
        self.assertEqual(self.poll()['assignment']['attempt'], assignment['attempt'])

    def test_upload_cannot_replace_client_version_with_servers_version(self):
        assignment = self.claim()
        archive, checksum = self.package(assignment, software=self.server['software'])
        with self.assertRaisesRegex(ValueError, 'package versions'):
            remote.accept(self.manager, self.owner, self.device, assignment['job']['id'],
                          assignment['attempt'], archive, checksum)
        self.assertEqual(self.manager.read(SHARED_OWNER, assignment['job']['id'])['state'], 'running')


if __name__ == '__main__': unittest.main()
