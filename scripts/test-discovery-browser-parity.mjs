import { readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { loadRuntime } from '../services/worker/app/exotic_runtime.mjs';

const [manifest, runtime, cache] = process.argv.slice(2);
if (!manifest || !runtime || !cache) throw new Error('Provide cases.json, built browser runtime and an owned temporary cache.');
const { python } = await loadRuntime(runtime, cache);
const root = path.dirname(manifest);
python.FS.mkdirTree('/parity');
python.FS.mount(python.FS.filesystems.NODEFS, { root }, '/parity');
python.globals.set('_cases', await readFile(manifest, 'utf8'));
const results = python.runPython(`
import gc,json
from pathlib import Path
from discovery_engine import search_assignment
cases=json.loads(_cases)
outputs=[]
for case in cases:
    if case['state']!='prepared':continue
    result=json.loads(search_assignment('/parity/'+Path(case['input']).name,lambda *_:None))
    result['tic']=case['tic']
    outputs.append(result)
    print('WASM search completed: '+case['tic'],flush=True)
    gc.collect()
json.dumps(outputs,allow_nan=False)
`);
await writeFile(path.join(root, 'browser.json'), results + '\n');
