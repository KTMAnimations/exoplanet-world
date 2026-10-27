import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec=importlib.util.spec_from_file_location('timing',Path(__file__).with_name('audit-discovery-panel-timing.py'))
timing=importlib.util.module_from_spec(spec)
spec.loader.exec_module(timing)


class TimingAuditTests(unittest.TestCase):
    def run_fixture(self, published):
        reference={'name':'fixture','label':1,'period_days':2.,'epoch_btjd':1.,'duration_hours':1.}
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name)
            (folder/'plan.json').write_text(json.dumps({'items':[{'tic':'1','cohort':'positive','references':[reference]}]}))
            (folder/'published-defaults.json').write_text(json.dumps(published))
            candidate={'rank':1,'period_days':2.,'epoch_btjd':1.5,'duration_hours':1.,'vetting':{'status':'clear'},'matches':[]}
            (folder/'1-result.json').write_text(json.dumps({'candidates':[candidate]}))
            return timing.run(folder)

    def source(self, name='planet'):
        return {'tic_id':'TIC 1','pl_name':name,'default_flag':1,'pl_orbper':2.,'pl_tranmid':2457001.5}

    def test_fixed_source_changes_only_sensitivity_result(self):
        result=self.run_fixture([self.source()])
        self.assertEqual(result['counts']['frozen']['matching_selected_alert'],0)
        self.assertEqual(result['counts']['published']['matching_selected_alert'],1)
        self.assertEqual(result['references'][0]['published_reference']['duration_hours'],1.)
        self.assertEqual(result['references'][0]['frozen_reference']['epoch_btjd'],1.)

    def test_ambiguous_identity_not_selected_by_best_fit(self):
        result=self.run_fixture([self.source('a'),self.source('b')])
        self.assertEqual(result['references'][0]['state'],'missing_or_ambiguous_published_identity')
        self.assertEqual(result['counts']['published']['references'],1)
        self.assertEqual(result['counts']['published']['matching_selected_alert'],0)

    def test_nondefault_or_duplicate_sources_rejected(self):
        with self.assertRaises(ValueError):self.run_fixture([{**self.source(),'default_flag':0}])
        with self.assertRaises(ValueError):self.run_fixture([self.source(),self.source()])


if __name__=='__main__':unittest.main()
