#!/usr/bin/env python3
import copy
import fcntl
import importlib.util
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch



def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


fixture = module('budget_fixture', 'test-discovery-seeded-runner.py')
budget = module('budget_adoption', 'adopt-discovery-seeded-budget.py')
runner = fixture.runner


class BudgetAdoptionTests(unittest.TestCase):
    def setUp(self):
        fixture.SeededRunnerTests.setUp(self)
        runner.freeze(self.manifest, self.output, 4, 2, 60)
        protocol = runner.read(self.output / 'protocol.json')
        self.destination = self.root / 'new-run'
        for name, limit, output in [('old-source',60000,self.output),('new-source',200000,self.destination)]:
            source = self.root / name
            for relative in protocol['source_files']:
                target = source / relative; target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(runner.SOURCE / relative,target)
            script = source / 'scripts/run-discovery-seeded-coverage.py'
            script.parent.mkdir(parents=True);shutil.copyfile(runner.__file__,script)
            joint = source / 'services/worker/app/discovery/joint.py'
            joint.write_text(joint.read_text().replace('MAX_TRIALS = 200000','MAX_TRIALS = '+str(limit)))
            value = copy.deepcopy(protocol)
            value.update(source=str(source),chunk_seconds=120 if name=='new-source' else 60,
                         source_files={p:runner.digest(source/p) for p in protocol['source_files']})
            runner.save(output/'protocol.json',value)
            for case in value['cases']:
                runner.save(output/'cases'/case['key']/'input.json',case)
        self.case = protocol['cases'][0]
        self.folder = self.output/'cases'/self.case['key']
        for number,state in enumerate(('complete','failed')):
            payload={'seed':self.case['seeds'][number],'input_sha256':self.case['input_sha256'],
                     'state':state,'candidates':[{'rank':1}],
                     **({'error':'ValueError: Period search exceeds this follow-up budget'} if state=='failed' else {})}
            runner.save(self.folder/f'seed-{number:03}.json',{'payload':payload,'sha256':runner.seed_digest(payload)})
        runner.save(self.output/'status.json',{'state':'terminal'})
        runner.save(self.output/'complete.json',{'state':'terminal',
                    'protocol_sha256':runner.digest(self.output/'protocol.json'),
                    'results':[{**protocol['tasks'][0],'task':0,'state':'terminal'}]})

    def test_adopt_only_complete_then_original_worker_reuses_it(self):
        from app.discovery import seeded_coverage
        files=['protocol.json','status.json','complete.json',
               f'cases/{self.case["key"]}/seed-000.json',f'cases/{self.case["key"]}/seed-001.json']
        before={f:(self.output/f).read_bytes() for f in files}
        receipt=budget.adopt(self.output,self.destination)
        self.assertEqual(receipt['completed_seeds_adopted'],1)
        self.assertEqual(receipt['remaining_seeds'],1)
        dest=self.destination/'cases'/self.case['key']
        self.assertEqual((dest/'seed-000.json').read_bytes(),(self.folder/'seed-000.json').read_bytes())
        self.assertFalse((dest/'seed-001.json').exists())
        new=budget.load_runner(self.destination)
        with patch.object(seeded_coverage,'follow_seed',return_value={'candidates':[{'rank':2}]}) as follow:
            new.worker(self.destination,0)
        follow.assert_called_once()
        self.assertEqual({f:(self.output/f).read_bytes() for f in files},before)
        self.assertEqual((dest/'seed-000.json').read_bytes(),before[f'cases/{self.case["key"]}/seed-000.json'])

    def test_live_run_refused_without_adoption(self):
        for root in (self.output,self.destination):
            with (root/'.lock').open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with self.assertRaisesRegex(ValueError,'still active'):
                    budget.adopt(self.output,self.destination)
        self.assertFalse((self.destination/'budget-adoption.json').exists())

    def test_other_scientific_changes_refused_even_with_updated_hash(self):
        p=self.destination/'protocol.json';protocol=runner.read(p)
        relative='services/worker/app/discovery/joint.py'
        joint=Path(protocol['source'])/relative
        joint.write_text(joint.read_text().replace("'alias_factors': [.5, 1., 2.]","'alias_factors': [.5, 1., 3.]"))
        protocol['source_files'][relative]=runner.digest(joint);runner.save(p,protocol)
        with self.assertRaisesRegex(ValueError,'beyond its execution budget'):
            budget.adopt(self.output,self.destination)
        self.assertFalse(any((self.destination/'cases').glob('*/seed-*.json')))

    def test_input_tampering_and_incomplete_parent_are_refused(self):
        status=self.output/'status.json';original=status.read_bytes()
        runner.save(status,{'state':'running'})
        with self.assertRaisesRegex(ValueError,'not terminal'):
            budget.adopt(self.output,self.destination)
        status.write_bytes(original)
        file=Path(self.case['prepared'])/'input-curves.npz';file.write_bytes(file.read_bytes()+b'changed')
        with self.assertRaisesRegex(ValueError,'Changed prepared photons'):
            budget.adopt(self.output,self.destination)
        self.assertFalse(any((self.destination/'cases').glob('*/seed-*.json')))

    def test_changed_seed_identity_refused(self):
        file=self.folder/'seed-000.json';saved=runner.read(file)
        saved['payload']['seed']['period_days']=999
        saved['sha256']=runner.seed_digest(saved['payload']);runner.save(file,saved)
        with self.assertRaisesRegex(ValueError,'Changed seed identity'):
            budget.adopt(self.output,self.destination)
        self.assertFalse(any((self.destination/'cases').glob('*/seed-*.json')))


if __name__=='__main__':unittest.main()
