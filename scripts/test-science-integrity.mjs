// Run after build:browser. Exercise the actual pinned NODEFS and Python APIs.
import { mkdtemp, writeFile, mkdir, rm } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { tmpdir } from 'node:os';
import path from 'node:path';
import assert from 'node:assert/strict';
import { loadRuntime } from '../services/worker/app/exotic_runtime.mjs';

const root = await mkdtemp(path.join(tmpdir(), 'science-integrity-'));
try {
  const data = Buffer.alloc(32 * 1024**2);
  for (let index = 0; index < data.length; index++) data[index] = index % 251;
  const inputs = path.join(root, 'inputs'); await mkdir(inputs);
  await writeFile(path.join(inputs, 'source.bin'), data);
  const { python } = await loadRuntime(path.resolve('public/browser'), path.join(root, 'cache'));
  python.FS.mkdirTree('/inputs');
  python.FS.mount(python.FS.filesystems.NODEFS, { root: inputs }, '/inputs');
  const result = JSON.parse(python.runPython(`
import json, time, hashlib, os
from pathlib import Path
from app.file_integrity import file_sha256
results = []
for offset in (0, 8193, ${data.length}):
    with open('/inputs/source.bin', 'rb') as stream:
        stream.seek(offset)
        start = time.monotonic()
        host = file_sha256(stream)
        elapsed = time.monotonic() - start
        assert stream.tell() == ${data.length}
        stream.seek(offset)
        start = time.monotonic()
        wasm = hashlib.file_digest(stream, 'sha256').hexdigest()
        wasm_elapsed = time.monotonic() - start
        assert host == wasm
        results.append(dict(offset=offset, sha256=host, host_seconds=elapsed, wasm_seconds=wasm_elapsed))
# MEMFS falls back without changing bytes or consuming a wrong native descriptor.
Path('/memory.bin').write_bytes(b'memory')
with open('/memory.bin','rb') as stream:
    assert file_sha256(stream) == hashlib.sha256(b'memory').hexdigest()
# An open file replaced at its pathname must still hash the original descriptor.
with open('/inputs/source.bin','rb') as stream:
    os.rename('/inputs/source.bin','/inputs/original.bin')
    Path('/inputs/source.bin').write_bytes(b'replaced')
    assert file_sha256(stream) == results[0]['sha256']
json.dumps(results)
`));
  assert.equal(result[0].sha256, createHash('sha256').update(data).digest('hex'));
  console.log(JSON.stringify({ identical_checksums: true, results: result }, null, 2));
} catch (error) {
  console.error(String(error.message).slice(-4000)); process.exitCode = 1;
} finally { await rm(root, { recursive: true, force: true }); }
