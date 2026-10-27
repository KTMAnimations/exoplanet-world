import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    result = importlib.util.module_from_spec(spec); spec.loader.exec_module(result)
    return result


planner = module('planner', 'plan-discovery-missed-signal-check.py')
summary = module('summary', 'summarize-discovery-missed-signals.py')


class CohortTests(unittest.TestCase):
    def test_selection_is_order_independent_and_keeps_distinct_hosts(self):
        hosts, records = [], []
        for group, label, recovered in [('miss', 'CP', False), ('recovered', 'CP', True), ('false', 'FP', True)]:
            for index in range(30):
                tic = f'{group}-{index}'
                hosts.append({'tic': tic, 'products': [{'provenance_name': 'SPOC'}]})
                records.append({'tic': tic, 'state': 'complete', 'scores': [{'toi': tic, 'disposition': label,
                    'scorable': True, 'within_declared_search': True, 'observable_periodic': True, 'recovered': recovered}]})
        a, b = planner.plan(hosts, records), planner.plan(hosts, reversed(records))
        self.assertEqual(a, b)
        self.assertEqual(len({h['tic'] for h in a['hosts']}), 64)

    def test_missing_current_result_remains_a_planned_target(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            score = {'toi': '1.01', 'disposition': 'CP', 'scorable': True,
                     'observable_periodic': True, 'within_declared_search': True, 'recovered': False}
            (root / 'plan.json').write_text(json.dumps({'scope': 'test', 'hosts': [{'tic': '1',
                'historical_cohort': 'missed_positive', 'historical_scores': [score]}]}))
            (root / 'execution.json').write_text('{}')
            result = summary.summarize(root)
            self.assertEqual(result['target_counts']['missed_positive'], {'planned_signals': 1, 'incomplete': 1})
            self.assertEqual(result['host_states'], {'missing': 1})


if __name__ == '__main__':
    unittest.main()
