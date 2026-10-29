import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { brotliCompressSync, brotliDecompressSync, gzipSync, gunzipSync } from 'node:zlib';
import { readRuntimeAsset } from '../services/worker/app/exotic_runtime.mjs';
import { scienceRuntimeAsset } from '../src/lib/science-runtime-asset.ts';

const bytes = Buffer.from('Pinned scientific library bytes\n'.repeat(500));
async function fixture(encoding, check) {
  const root = await mkdtemp(join(tmpdir(), 'science-transfer-'));
  const previous = process.cwd();
  try {
    const directory = join(root, 'public/browser/pyodide/0.26.4');
    await mkdir(directory, {recursive:true});
    await writeFile(join(directory, 'library.whl.'+encoding), encoding === 'br' ? brotliCompressSync(bytes) : gzipSync(bytes));
    process.chdir(root);
    await check();
  } finally { process.chdir(previous); await rm(root,{recursive:true,force:true}); }
}
const request = encoding => new Request('https://example.invalid/api/browser/runtime/0.26.4/library.whl', {headers: encoding ? {'Accept-Encoding':encoding} : {}});
const body = async response => Buffer.from(await response.arrayBuffer());

test('Brotli and identity responses decode to the exact pinned library bytes', async () => {
  await fixture('br', async () => {
    assert.deepEqual(await readRuntimeAsset(join(process.cwd(),'public/browser'),'library.whl'),bytes);
    const compressed = await scienceRuntimeAsset(request('gzip, br'), '0.26.4', 'library.whl');
    assert.equal(compressed.headers.get('content-encoding'),'br');
    assert.equal(compressed.headers.get('vary'),'Accept-Encoding');
    assert.deepEqual(brotliDecompressSync(await body(compressed)),bytes);
    for (const encoding of [undefined, 'gzip', 'br;q=0']) {
      const identity = await scienceRuntimeAsset(request(encoding),'0.26.4','library.whl');
      assert.equal(identity.headers.get('content-encoding'),null);
      assert.deepEqual(await body(identity),bytes);
    }
  });
});
test('existing helpers receive a real gzip file at the legacy download URL', async () => {
  await fixture('br', async () => {
    const response=await scienceRuntimeAsset(request(),'0.26.4','library.whl',true);
    assert.equal(response.headers.get('content-type'),'application/gzip');
    assert.equal(response.headers.get('content-encoding'),null);
    assert.deepEqual(gunzipSync(await body(response)),bytes);
  });
});
test('old gzip runtime directories remain readable', async () => {
  await fixture('gz',async () => {
    assert.deepEqual(await readRuntimeAsset(join(process.cwd(),'public/browser'),'library.whl'),bytes);
    const response=await scienceRuntimeAsset(request('gzip'),'0.26.4','library.whl');
    assert.equal(response.headers.get('content-encoding'),'gzip');
    assert.deepEqual(gunzipSync(await body(response)),bytes);
    const identity=await scienceRuntimeAsset(request(),'0.26.4','library.whl');
    assert.deepEqual(await body(identity),bytes);
  });
});
test('unknown versions, missing libraries and unsafe paths remain unavailable',async () => {
  await fixture('br',async () => {
    for (const file of ['../library.whl','.env','library.whl.br','library.whl.gz','missing.whl']) {
      assert.equal((await scienceRuntimeAsset(request(),'0.26.4',file)).status,404);
    }
    assert.equal((await scienceRuntimeAsset(request(),'unknown','library.whl')).status,404);
  });
});
