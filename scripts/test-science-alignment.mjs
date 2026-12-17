// Run after build:browser. Reproduce the large-image fallback in pinned WASM.
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import assert from 'node:assert/strict';
import { loadRuntime } from '../services/worker/app/exotic_runtime.mjs';

const cache = await mkdtemp(path.join(tmpdir(), 'science-alignment-'));
try {
  const { python } = await loadRuntime(path.resolve('public/browser'), cache);
  const parity = JSON.parse(python.runPython(await readFile(new URL('./fixtures/alignment-kernel-parity.py', import.meta.url), 'utf8')));
  assert.equal(parity.exact, true);
  assert.equal(parity.host_calls, parity.cases * parity.policies);
  console.log('Host-kernel scientific parity: PASS', parity);
  const code = await readFile(new URL('./fixtures/alignment-memory.py', import.meta.url), 'utf8');
  const result = JSON.parse(python.runPython(code));
  assert.equal(result.exact, true);
  assert.equal(result.fallback_calls, 4);
  console.log('Large-image WASM alignment: PASS', result);
  const fullFrame = JSON.parse(python.runPython(await readFile(new URL('./fixtures/alignment-full-frame.py', import.meta.url), 'utf8')));
  assert.equal(fullFrame.exact, true);
  assert.equal(fullFrame.full_view_available, false);
  assert.equal(fullFrame.fallback_calls, 2);
  console.log('Full-frame WASM alignment: PASS', fullFrame);
} catch (error) {
  console.error(String(error.message).slice(-4000)); process.exitCode = 1;
} finally { await rm(cache, { recursive: true, force: true }); }
