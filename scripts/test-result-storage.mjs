import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, mkdir, writeFile, readFile, rm, rename, symlink } from 'node:fs/promises';
import { readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { execFileSync } from 'node:child_process';
import vm from 'node:vm';
import ts from 'typescript';
import { resultFileSource } from '../src/lib/result-files.ts';
import { zipStream } from '../src/lib/zip.ts';
import { readArchive } from '../src/lib/aavso-archive.ts';
import * as gallery from '../src/lib/gallery.ts';

async function fixture(t) {
  const root = await mkdtemp(join(tmpdir(), 'compressed-results-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const id = '00000000-0000-0000-0000-000000000001', directory = join(root, id);
  await mkdir(directory);
  const files = new Map([
    ['output/AAVSO_target.txt', Buffer.from('#OBSCODE=TEST\n#EXOPLANET_NAME=WASP-2 b\n#EMAIL=private@example.test\n2459999,1,.01,1\n')],
    ['output/temp/FinalParams_target.json', Buffer.from('{"radius":0.15}')],
    ['output/temp/FinalLightCurve_target.csv', Buffer.from('time,flux\n2459999,1\n'.repeat(100))],
    ['output/FinalLightCurve_target.png', Buffer.from([137,80,78,71,0,255])],
    ['output/秘密.txt', Buffer.from('Unicode scientific notes')],
    ['output/empty.txt', Buffer.alloc(0)],
    ['output/inits.json', Buffer.from('private configuration')],
  ]);
  // Interoperate with the real worker's ZIP producer, not just the JS writer.
  const script = 'import sys,json,base64,zipfile\nwith zipfile.ZipFile(sys.argv[1],"w",compression=zipfile.ZIP_DEFLATED,compresslevel=9) as z:\n for name,data in json.loads(sys.argv[2]): z.writestr(name,base64.b64decode(data))';
  execFileSync('python3', ['-c', script, join(directory, 'results.zip'), JSON.stringify([...files].map(([n,d]) => [n,d.toString('base64')]))]);
  return { root, id, directory, files };
}

test('compacted originals are read byte-for-byte without extracting the archive', async t => {
  const f = await fixture(t);
  for (const [name, data] of f.files) {
    const source = await resultFileSource(f.directory, name);
    assert.equal(source.size, data.length);
    assert.deepEqual(await source.read(), data);
  }
  await assert.rejects(readFile(join(f.directory, 'output/FinalLightCurve_target.png')), { code: 'ENOENT' });
  assert.equal(await resultFileSource(f.directory, 'output/missing.csv'), null);
  assert.equal(await resultFileSource(f.directory, 'inits.json'), null, 'Only output members have archive fallback');
  for (const path of ['../private.txt', '/etc/passwd', 'output/../inits.json', 'output\\private.txt']) {
    assert.equal(await resultFileSource(f.directory, path), null);
  }
});

test('member limits, corruption, cancellation and symlinked archives fail safely', async t => {
  const f = await fixture(t);
  await assert.rejects(resultFileSource(f.directory, 'output/temp/FinalLightCurve_target.csv', 10), /too large/);
  const source = await resultFileSource(f.directory, 'output/FinalLightCurve_target.png');
  await assert.rejects(source.read(AbortSignal.abort()), { name: 'AbortError' });
  const archive = join(f.directory, 'results.zip'), bytes = await readFile(archive);
  const damaged = Buffer.from(bytes);
  // Corrupt a stored CRC in the central directory, leaving bounds/decompression valid.
  const central = damaged.indexOf(Buffer.from([0x50,0x4b,0x01,0x02]));
  damaged.writeUInt32LE(0, central + 16);
  await writeFile(archive, damaged);
  const report = await resultFileSource(f.directory, 'output/AAVSO_target.txt');
  await assert.rejects(report.read(), /checksum/);
  await writeFile(archive, bytes.subarray(0, 16));
  await assert.rejects(resultFileSource(f.directory, 'output/AAVSO_target.txt'), /Invalid/);
  await rename(archive, join(f.root, 'external.zip'));
  await symlink(join(f.root, 'external.zip'), archive);
  await assert.rejects(resultFileSource(f.directory, 'output/AAVSO_target.txt'), /path/);
});

test('open readers tolerate loose-to-archive compaction and archive-to-loose restoration', async t => {
  const f = await fixture(t), name = 'output/AAVSO_target.txt';
  const archived = await resultFileSource(f.directory, name);
  await mkdir(join(f.directory, 'output'));
  await writeFile(join(f.directory, name), f.files.get(name));
  const loose = await resultFileSource(f.directory, name);
  await rm(join(f.directory, name));
  assert.deepEqual(await loose.read(), f.files.get(name));
  await writeFile(join(f.directory, name), f.files.get(name));
  await rm(join(f.directory, 'results.zip'));
  assert.deepEqual(await archived.read(), f.files.get(name));
});

test('public gallery ZIPs and geometry read compacted results through the existing allowlist and privacy filter', async t => {
  const f = await fixture(t), exports = {};
  const artifacts = [...f.files].map(([path,data]) => ({path,name:path.split('/').at(-1),size:data.length,kind:path.endsWith('AAVSO_target.txt')?'report':'other'}));
  const mocks = {
    'node:path': await import('node:path'),
    '@/lib/db': {query:async()=>({rows:[{id:f.id,artifacts,submission:{receiptUrl:'https://apps.aavso.org/exosite/g/123/'}}]})},
    '@/lib/gallery':gallery,'@/lib/fit-snr':{},'@/lib/zip':await import('../src/lib/zip.ts'),
    '@/lib/result-files':{resultFileSource},'@/lib/aavso-archive':{recordExists:async()=>true},
  };
  const source = ts.transpileModule(readFileSync(new URL('../src/lib/gallery-server.ts',import.meta.url),'utf8'), {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
  vm.runInNewContext(source,{exports,require:name=>mocks[name],process:{env:{EXOPLANET_WORLD_WORK_ROOT:f.root}},Buffer});
  const download = await exports.publicDownload(f.id);
  const bytes = Buffer.from(await new Response(zipStream(download.files)).arrayBuffer()), entries=readArchive(bytes);
  assert.equal(entries.size, 4);
  assert.equal(entries.has('output/inits.json'),false);
  assert.doesNotMatch(entries.get('output/AAVSO_target.txt').toString(), /private@example/);
  for (const [name,data] of entries) if (!name.endsWith('AAVSO_target.txt')) assert.deepEqual(data,f.files.get(name));
  const input = await exports.publicTransitInputs(f.id);
  assert.equal(input.curve, f.files.get('output/temp/FinalLightCurve_target.csv').toString());
  assert.deepEqual(await exports.publicFile(f.id,'output/FinalLightCurve_target.png'),f.files.get('output/FinalLightCurve_target.png'));
  assert.equal(await exports.publicFile(f.id,'output/inits.json'),null);
});

test('private artifact downloads preserve original bytes and enforce account ownership before archive access', async t => {
  const f = await fixture(t), exports = {};
  let signedIn = false, owned = false;
  const mocks = {
    'node:fs/promises': await import('node:fs/promises'), 'node:path':await import('node:path'), 'node:stream':await import('node:stream'),
    'next/server':{NextResponse:{json:(data,options)=>Response.json(data,options)}},
    '@/lib/session':{requireUser:async()=>{if(!signedIn) throw new Response('Sign in',{status:401});return{id:'owner'};}},
    '@/lib/db':{query:async()=>({rows:owned?[{artifacts:[{path:'output/AAVSO_target.txt'}]}]:[]})},
    '@/lib/result-files':{resultFileSource}, '@/lib/worker':{},
  };
  const source=ts.transpileModule(readFileSync(new URL('../src/app/api/jobs/[id]/artifacts/[...artifact]/route.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
  vm.runInNewContext(source,{exports,require:name=>mocks[name],process:{env:{EXOPLANET_WORLD_WORK_ROOT:f.root}},Buffer,Uint8Array,Response});
  const request=new Request('https://example.test/artifact');
  const context=path=>({params:Promise.resolve({id:f.id,artifact:path.split('/')})});
  assert.equal((await exports.GET(request,context('output/AAVSO_target.txt'))).status,401);
  signedIn=true;
  assert.equal((await exports.GET(request,context('output/AAVSO_target.txt'))).status,404);
  owned=true;
  assert.equal((await exports.GET(request,context('results.zip'))).status,404);
  const response=await exports.GET(request,context('output/AAVSO_target.txt'));
  assert.equal(response.status,200);
  assert.equal(response.headers.get('Cache-Control'),'private, no-store');
  assert.deepEqual(Buffer.from(await response.arrayBuffer()),f.files.get('output/AAVSO_target.txt'));
});
