import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

spec=importlib.util.spec_from_file_location('summary',Path(__file__).with_name('summarize-discovery-qlp-transfer.py'))
summary=importlib.util.module_from_spec(spec);spec.loader.exec_module(summary)


class PairingTests(unittest.TestCase):
    def fixture(self, root):
        (root/'plan.json').write_text(json.dumps({'scope':'fixture','hosts':[{'tic':'1','cohort':'confirmed',
            'references':[{'toi':'1.01','tfopwg_disp':'CP'}]}]}))
        (root/'execution.json').write_text('{}');(root/'1').mkdir()
        return {'state':'complete','inputs':[{'product':{'dataURL':'fixture'},'sha256':'a'*64}],
                'scores':[{'toi':'1.01','scorable':True,'within_declared_search':True,'observable_periodic':True,
                           'covered_events':3,'recovered':True,'retained_for_review':True}], 'review_alert_ranks':[1]}

    def test_failed_arm_is_not_counted_as_a_lost_planet(self):
        with TemporaryDirectory() as folder:
            root=Path(folder);native=self.fixture(root)
            (root/'1/native.json').write_text(json.dumps(native))
            (root/'1/transfer.json').write_text(json.dumps({'state':'failed','error':'fixture timeout'}))
            result=summary.summarize(root);counts=result['counts']['confirmed']
            self.assertEqual(counts['planned_reference_signals'],1)
            self.assertEqual(counts['paired_complete_hosts'],0)
            self.assertNotIn('strict_alert_losses',counts)

    def test_changed_bytes_invalidate_comparison(self):
        with TemporaryDirectory() as folder:
            root=Path(folder);data=self.fixture(root)
            (root/'1/native.json').write_text(json.dumps(data))
            data['inputs'][0]['sha256']='b'*64
            (root/'1/transfer.json').write_text(json.dumps(data))
            result=summary.summarize(root)
            self.assertFalse(result['comparison_valid'])
            self.assertEqual(result['identity_or_coverage_violations'],[{'tic':'1','kind':'input_bytes'}])


if __name__=='__main__':unittest.main()
