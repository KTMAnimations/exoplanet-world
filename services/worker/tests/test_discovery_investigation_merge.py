"""Compatibility between investigation features and staged Discovery evidence."""
import asyncio
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from fastapi import HTTPException

from app.discovery import cadence
from app.discovery.api import InvestigationRequest, router
from app.discovery.archive import atomic_json

def setUpModule():
    # Archive checks reach Gaia, VizieR, ZTF and LCO; test_archive_checks covers them.
    global _archive_checks
    _archive_checks = patch('app.discovery.investigation_science.archive_checks', return_value={'rows': []})
    _archive_checks.start()


def tearDownModule():
    _archive_checks.stop()


class InvestigationMergeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name) / 'job'
        self.directory.mkdir()
        env = patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT': self.tmp.name,
                                      'EXORELAY_WORK_ROOT': self.tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def test_investigation_export_includes_binary_cadences_and_both_source_replays(self):
        owner, job, investigation = [uuid4() for _ in range(3)]
        cadence.write_curve(self.directory, '123', ['time_btjd', 'flux'], [[1.25, .999], [1.5, 1.]])
        for name in ('investigation.json', 'source-check.json', 'validation-input.json'):
            atomic_json(self.directory / name, {'retained': True})
        (self.directory / 'report.txt').write_text('Unresolved source evidence')
        atomic_json(self.directory / 'dossier.json', {'schema': 1, 'planet_validated': False})
        (self.directory / 'dossier.md').write_text('# Unresolved scientific questions')
        prior_name = f'prior-attempts/{uuid4()}/investigation.json'
        (self.directory / prior_name).parent.mkdir(parents=True)
        prior_report = b'{"science_state":"awaiting_data"}'
        (self.directory / prior_name).write_bytes(prior_report)
        pixels = self.directory / 'pixel-evidence'
        pixels.mkdir()
        (pixels / 'retained-kernel.bsp').write_bytes(b'kernel evidence')
        source = self.directory / 'investigation-source' / 'app' / 'discovery'
        source.mkdir(parents=True)
        (source / 'investigation_science.py').write_text('# frozen investigation source\n')
        reviews = Path(self.tmp.name) / 'surveys' / str(owner) / 'reviews' / f'{job}.json'
        contributions = reviews.parent.parent / 'investigation-contributions'
        contributions.mkdir(parents=True)
        atomic_json(contributions / f'{investigation}.json', {'private': 'this account'})
        manager = SimpleNamespace(
            status=lambda *_: {'results': [{'tic': '123'}], 'investigation_id': str(investigation)},
            directory=lambda *_: self.directory, reviews=lambda *_: reviews)
        endpoint = next(route.endpoint for route in router(manager, lambda: None).routes
                        if route.path.endswith('/jobs/{job_id}/export'))
        response = endpoint(owner, job)

        async def consume():
            try:
                return b''.join([part async for part in response.body_iterator])
            finally:
                await response.background()

        with zipfile.ZipFile(io.BytesIO(asyncio.run(consume()))) as archive:
            names = archive.namelist()
            self.assertEqual(len(names), len(set(names)))
            for name in ('curve-123.npz', 'curve-123.meta.json', 'TIC-123.csv', 'investigation.json',
                         'source-check.json', 'validation-input.json', 'report.txt', 'dossier.json', 'dossier.md',
                         'pixel-evidence/retained-kernel.bsp', 'your-contribution.json',
                         'investigation-source/app/discovery/investigation_science.py',
                         'replot_source.py', 'replot_investigation_source.py'):
                self.assertIn(name, names)
            self.assertEqual(archive.read('pixel-evidence/retained-kernel.bsp'), b'kernel evidence')
            self.assertEqual(archive.read(prior_name), prior_report)
            self.assertIn(b'investigation_science', archive.read('replot_investigation_source.py'))
            self.assertIn(b'pixel_review', archive.read('replot_source.py'))
            for replay in ('replot.py', 'replot_combined.py', 'replot_source.py', 'replot_investigation_source.py'):
                self.assertIn(b"os.environ['EXOPLANET_WORLD_WORK_ROOT'] = os.environ['EXORELAY_WORK_ROOT']", archive.read(replay))
            self.assertIn(b'1.25', archive.read('TIC-123.csv'))

    def test_enhanced_candidate_ranks_are_investigable_and_source_figures_accessible(self):
        request = InvestigationRequest(job_id=uuid4(), tic='123', rank=6)
        self.assertEqual(request.rank, 6)
        filename = 'figure-123-source-6.png'
        (self.directory / filename).write_bytes(b'png')
        manager = SimpleNamespace(read=lambda *_: {}, directory=lambda *_: self.directory)
        endpoint = next(route.endpoint for route in router(manager, lambda: None).routes
                        if route.path.endswith('/figures/{filename}'))
        self.assertEqual(endpoint(uuid4(), uuid4(), filename).path, self.directory / filename)
        (self.directory / 'figure-123-neighbors-1.png').write_bytes(b'png')
        self.assertEqual(endpoint(uuid4(), uuid4(), 'figure-123-neighbors-1.png').path, self.directory / 'figure-123-neighbors-1.png')
        with self.assertRaises(HTTPException):
            endpoint(uuid4(), uuid4(), 'archive-checks.json')

    def test_process_routes_investigations_and_evidence_stages_independently(self):
        from app.discovery import process
        for operation in ('investigate', 'source', 'render'):
            with self.subTest(operation=operation):
                atomic_json(self.directory / 'job.json', {'operation': operation})
                with patch('app.discovery.investigation_science.run') as investigate, \
                     patch.object(process, 'evidence_stage') as stage:
                    process.main(self.directory)
                if operation == 'investigate':
                    investigate.assert_called_once()
                    stage.assert_not_called()
                else:
                    stage.assert_called_once()
                    investigate.assert_not_called()

    def test_later_render_stage_retains_investigation_provenance(self):
        from app.discovery.manager import DiscoveryManager
        from app.discovery.process import inherit_evidence
        parent = Path(self.tmp.name) / 'parent'
        parent.mkdir()
        for name in ('investigation.json', 'original-result.json', 'report.txt', 'pixel-evidence/timing/orbit.bsp',
                     'investigation-source/app/discovery/investigation_science.py'):
            path = parent / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('retained evidence')
        with patch.object(DiscoveryManager, 'directory', return_value=parent):
            inherit_evidence(self.directory, {'owner': str(uuid4()), 'parent_job': str(uuid4())})
        for original in parent.rglob('*'):
            if original.is_file():
                self.assertEqual((self.directory / original.relative_to(parent)).read_bytes(), original.read_bytes())


if __name__ == '__main__':
    unittest.main()
