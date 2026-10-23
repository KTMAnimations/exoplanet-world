import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from app.storage import cleanup_generated, mark_submitted


class SubmittedStorageTests(unittest.TestCase):
    def test_only_confirmed_successful_jobs_expire_inputs_and_keep_downloads(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work, data = root / 'work', root / 'data'
            work.mkdir(); data.mkdir()
            jobs = []
            for i, state in enumerate(['succeeded', 'failed', 'running', 'succeeded']):
                job = work / f'00000000-0000-0000-0000-{i:012d}'
                jobs.append(job)
                for folder in ['dataset', 'science-input', 'output', 'previous-attempts']:
                    (job / folder).mkdir(parents=True)
                    (job / folder / 'image.fits.fz').write_bytes(b'fits')
                (job / 'dataset' / 'provenance.json').write_text('{}')
                (job / 'output' / 'report.txt').write_text('report')
                (job / 'output' / 'plot.png').write_bytes(b'plot')
                (job / 'observing-setup.json').write_text('{}')
                upload = data / job.name
                upload.mkdir()
                (upload / 'input.zip').write_bytes(b'zip')
                (upload / 'input.txt').write_text('report upload')
                if i < 3:
                    mark_submitted(job, 'https://apps.aavso.org/exosite/g/123')
            states = {job.name: state for job, state in zip(jobs, ['succeeded', 'failed', 'running', 'succeeded'])}
            result = cleanup_generated(work, states)
            self.assertEqual(result['submitted_input_bytes'], 8)
            for i, job in enumerate(jobs):
                self.assertEqual((job / 'dataset' / 'image.fits.fz').exists(), i != 0)
                self.assertTrue((data / job.name / 'input.zip').exists())
                for file in ['output/image.fits.fz', 'output/report.txt', 'output/plot.png',
                             'previous-attempts/image.fits.fz', 'observing-setup.json', 'dataset/provenance.json']:
                    if i == 0 and file.startswith('output/'):
                        with zipfile.ZipFile(job / 'results.zip') as archive:
                            expected = {'output/image.fits.fz': b'fits', 'output/report.txt': b'report', 'output/plot.png': b'plot'}
                            self.assertEqual(archive.read(file), expected[file])
                    else:
                        self.assertTrue((job / file).is_file(), file)
                self.assertTrue((data / job.name / 'input.txt').exists())
            marker = json.loads((jobs[0] / 'submitted-input-retention.json').read_text())
            self.assertEqual(marker['removed_bytes'], 8)
            self.assertIn('completed_at', marker)
            self.assertEqual(cleanup_generated(work, states)['submitted_input_bytes'], 0)

    def test_bad_receipts_and_symlinks_cannot_delete_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            job = root / '00000000-0000-0000-0000-000000000001'
            job.mkdir()
            for receipt in ['', 'https://example.com/exosite/g/1', 'https://apps.aavso.org/exosite/g/1?x=1']:
                with self.assertRaises(ValueError):
                    mark_submitted(job, receipt)
            outside = root / 'outside'
            outside.mkdir()
            (outside / 'raw.fits').write_bytes(b'original')
            (job / 'dataset').symlink_to(outside, target_is_directory=True)
            mark_submitted(job, 'https://apps.aavso.org/exosite/d/123')
            cleanup_generated(root, {job.name: 'succeeded'})
            self.assertEqual((outside / 'raw.fits').read_bytes(), b'original')


if __name__ == '__main__':
    unittest.main()
