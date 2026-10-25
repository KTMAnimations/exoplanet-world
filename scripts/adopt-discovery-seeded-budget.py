#!/usr/bin/env python3
"""Reuse completed frozen seeds after increasing only the period-grid budget.

Both runs must be idle, the parent first pass terminal, and the destination
freshly frozen. No completed result, grid spacing, threshold, or input changes.
Incomplete parent seeds are recorded but not adopted as completed work.
"""
from contextlib import ExitStack
import fcntl
import importlib.util
from pathlib import Path
import re
import shutil


def load_runner(root):
    import json
    protocol = json.loads((root / 'protocol.json').read_text())
    file = Path(protocol['source']) / 'scripts/run-discovery-seeded-coverage.py'
    spec = importlib.util.spec_from_file_location('budget_runner_' + root.name, file)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    runner.verify(root)
    return runner


def require(ok, message):
    if not ok:
        raise ValueError(message)


def compatibility(old, new):
    """Only one integer assignment may differ in any scientific source file."""
    for key in ('manifest_sha256', 'script_sha256', 'dependencies', 'python',
                'hosts', 'cases', 'tasks', 'chunk_size', 'method', 'missing_extractions'):
        require(old[key] == new[key], 'Changed frozen comparison: ' + key)
    require(1 <= new['workers'] <= old['workers'] and new['chunk_seconds'] >= old['chunk_seconds'],
            'Recovery must not increase concurrency or reduce execution time.')
    before, after = old['source_files'], new['source_files']
    joint = 'services/worker/app/discovery/joint.py'
    require(set(before) == set(after), 'Scientific module set changed.')
    require({name for name in before if before[name] != after[name]} == {joint},
            'Only the joint search budget may change.')
    texts = [(Path(p['source']) / joint).read_text() for p in (old, new)]
    matches = [list(re.finditer(r'^MAX_TRIALS = ([0-9]+)$', text, re.M)) for text in texts]
    require(all(len(found) == 1 for found in matches), 'Unrecognized trial-budget declaration.')
    values = [int(found[0].group(1)) for found in matches]
    normalized = [text[:found[0].start(1)] + '<BUDGET>' + text[found[0].end(1):]
                  for text, found in zip(texts, matches)]
    require(normalized[0] == normalized[1], 'Joint science changed beyond its execution budget.')
    require(0 < values[0] < values[1] <= 1000000, 'Invalid budget extension.')
    return {'old_max_trials': values[0], 'new_max_trials': values[1],
            'old_joint_sha256': before[joint], 'new_joint_sha256': after[joint]}


def adopt(parent, output):
    parent, output = parent.resolve(), output.resolve()
    require(parent != output, 'Recovery needs a separate frozen run.')
    with ExitStack() as stack:
        for root in sorted((parent, output)):
            lock = stack.enter_context((root / '.lock').open('a'))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError('A frozen run is still active.') from error
        old_runner, new_runner = load_runner(parent), load_runner(output)
        old, new = old_runner.verify(parent), new_runner.verify(output)
        change = compatibility(old, new)
        end = old_runner.read(parent / 'complete.json')
        require(end['state'] == old_runner.read(parent / 'status.json')['state'] == 'terminal'
                and end['protocol_sha256'] == old_runner.digest(parent / 'protocol.json'),
                'Parent first pass is not terminal.')
        results = end['results']
        require(len(results) == len(old['tasks'])
                and {r['task'] for r in results} == set(range(len(old['tasks']))),
                'Parent task coverage is incomplete.')
        for r in results:
            require(all(r[k] == old['tasks'][r['task']][k] for k in ('case','seeds'))
                    and r['state'] in ('terminal','failed','timeout_unresolved'),
                    'Changed parent task identity.')
        require(not any((output / name).exists() for name in ('status.json','complete.json','budget-adoption.json')),
                'Destination has already run or been adopted.')
        require(not any((output / 'cases').glob('*/seed-*.json')), 'Destination already contains seeds.')
        records, copies = [], []
        protected = {name: old_runner.digest(parent / name) for name in ('protocol.json','complete.json','status.json')}
        for case in old['cases']:
            for root, runner in ((parent,old_runner),(output,new_runner)):
                require(runner.read(root / 'cases' / case['key'] / 'input.json') == case, 'Changed case specification.')
            prepared = Path(case['prepared'])
            for name, key in (('input-curves.npz','input_sha256'),('input-curves.json','metadata_sha256')):
                require(old_runner.digest(prepared / name) == case[key], 'Changed prepared photons.')
            for number in range(len(case['seeds'])):
                relative = Path('cases') / case['key'] / f'seed-{number:03}.json'
                saved = old_runner.saved_seed(parent / relative, case, number)
                state = saved['state'] if saved else 'unvisited'
                require(state in ('complete','running','failed','unvisited'), 'Unknown parent seed state.')
                item = {'path':str(relative),'state':state,
                        'sha256':old_runner.digest(parent / relative) if saved else None}
                records.append(item)
                if state == 'complete':
                    copies.append(item)
        # Validate everything before publishing any adopted evidence.
        for item in copies:
            src, dst = parent / item['path'], output / item['path']
            temporary = dst.with_suffix('.adopting')
            shutil.copyfile(src, temporary)
            require(new_runner.digest(temporary) == item['sha256'], 'Copied seed differs from parent.')
            temporary.replace(dst)
        require(all(old_runner.digest(parent / name) == sha for name,sha in protected.items()),
                'Parent execution records changed.')
        receipt = {'scope':__doc__, 'script_sha256':new_runner.digest(Path(__file__)),
                   'parent':str(parent),'parent_protocol_sha256':protected['protocol.json'],
                   'new_protocol_sha256':new_runner.digest(output / 'protocol.json'),
                   'budget_change':change,'parent_seeds':records,'completed_seeds_adopted':len(copies),
                   'remaining_seeds':len(records)-len(copies),
                   'selection':'Every completed seed, using execution state only; no labels or scores.'}
        new_runner.save(output / 'budget-adoption.json', receipt)
        return receipt


if __name__ == '__main__':
    import argparse, json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--parent',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    receipt = adopt(args.parent,args.output)
    print(json.dumps({k:receipt[k] for k in ('budget_change','completed_seeds_adopted','remaining_seeds')}))
