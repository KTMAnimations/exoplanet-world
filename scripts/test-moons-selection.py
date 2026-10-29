"""Data-only selection, unique events, and exclusion before orbital compute."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'services/worker'))
from app.moons.selection import assess,prescreen


def target():
    return {'parameters':{'pl_orbper':5.,'st_rad':1.,'pl_bmasse':5.,'pl_rade':1.5},
            'coverage':{'products':[{'t_min':100.,'t_max':200.}]}}


def events(count=10):
    return [{'state':'measured','flags':[],'midpoint_btjd':101.+5*i,'midpoint_error_seconds':20.,
             'duration_hours':2.,'depth_ppm':500.,'depth_error_ppm':50.,'cycle':i,'sector':1} for i in range(count)]


class Selection(unittest.TestCase):
    def test_any_size_with_ten_precise_transits_passes_without_a_timing_signal(self):
        result=assess(target(),[{'events':events()}],complete=True)
        self.assertEqual(result['state'],'eligible')
        self.assertEqual(result['usable_transits'],10)

    def test_nine_or_flagged_low_snr_and_imprecise_transits_fail(self):
        for change in ({'state':'flagged'},{'flags':['Correlated noise']},{'depth_error_ppm':150.},
                       {'midpoint_error_seconds':800.},{'midpoint_btjd':float('nan')}):
            rows=events();rows[-1].update(change)
            result=assess(target(),[{'events':rows}],complete=True)
            self.assertEqual(result['state'],'insufficient-data',change)
            self.assertEqual(result['usable_transits'],9)
        self.assertEqual(assess(target(),[{'events':events(9)}],complete=False)['state'],'screening')

    def test_overlapping_campaigns_do_not_duplicate_transits(self):
        rows=events(5);duplicates=[{**row,'cycle':row['cycle']+400,'sector':-2} for row in rows]
        result=assess(target(),[{'events':rows},{'events':duplicates}],complete=True)
        self.assertEqual(result['usable_transits'],5)
        self.assertEqual(result['state'],'insufficient-data')

    def test_metadata_can_reject_but_never_certify_data(self):
        value=target();self.assertEqual(prescreen(value)['state'],'screening')
        value['coverage']['products']=[{'t_min':100.,'t_max':120.}]*3
        self.assertEqual(prescreen(value)['maximum_possible_transits'],5)
        value['coverage']['products']=[{'mission':'Kepler','t_min':None,'t_max':None}]
        self.assertEqual(prescreen(value)['state'],'screening')
        self.assertEqual(assess(value,[],complete=True)['state'],'insufficient-data')
        value['parameters']['pl_bmasse']=None
        self.assertEqual(prescreen(value)['state'],'parameters-needed')


if __name__=='__main__':unittest.main(verbosity=2)
