import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('panel',Path(__file__).with_name('summarize-discovery-current-panel.py'))
panel=importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel)
from app.discovery.covariance.policy import VERSION


class GradingTests(unittest.TestCase):
    def fixture(self, disposition='FP'):
        return {'candidates':[{'rank':1,'matches':[],'vetting':{'status':'clear'},
                              'covariance_review':{'version':VERSION,'origin':'native','alert':False}},
                             {'rank':2,'matches':[],'vetting':{'status':'not_evaluated'},
                              'covariance_review':{'version':VERSION,'origin':'covariance','alert':True}}],
                'scores':[{'toi':'fixture','disposition':disposition,'scorable':True,'covered_events':3,
                           'observable_periodic':True,'within_declared_search':True,'matched_ranks':[1],'aliases':[2]}]}

    def test_negative_alias_counts_but_positive_alias_is_not_recovery(self):
        self.assertTrue(panel.grade(self.fixture())['signals'][0]['current_alert'])
        self.assertFalse(panel.grade(self.fixture('CP'))['signals'][0]['current_alert'])

    def test_native_excludes_covariance_hypotheses_and_ignores_model_veto(self):
        result=panel.grade(self.fixture())
        self.assertEqual(result['native_alert_ranks'],[1])
        self.assertEqual(result['current_alert_ranks'],[2])

    def test_unknown_labels_not_negative_and_missing_coverage_stays_visible(self):
        self.assertEqual(panel.grade(self.fixture('PC'))['signals'],[])
        data=self.fixture();data['scores'][0]['observable_periodic']=False
        signal=panel.grade(data)['signals'][0]
        self.assertFalse(signal['eligible_coverage'])
        self.assertTrue(signal['current_alert'])


if __name__=='__main__':unittest.main()
