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
        stream.seek(offset)
        start = time.monotonic()
        assert file_sha256(stream) == host
        reused_elapsed = time.monotonic() - start
        assert stream.tell() == ${data.length}
        results.append(dict(offset=offset, sha256=host, host_seconds=elapsed,
                            reused_seconds=reused_elapsed, wasm_seconds=wasm_elapsed))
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
  const lco = JSON.parse(python.runPython(`
from pathlib import Path
from unittest.mock import patch
import numpy as np
from astropy.io import fits
from app.lco_inputs import native_lco_inputs
from app import lco_inputs
root = Path('/inputs/lco')
(root / 'dataset').mkdir(parents=True)
(root / 'science-input').mkdir()
header = fits.Header(dict(ORIGIN='LCOGT', RLEVEL=91, L1IDBIAS='bias', L1IDFLAT='flat'))
signal = np.arange(64 * 64, dtype=np.float32).reshape(64, 64)
mask = np.zeros(signal.shape, dtype=np.uint8)
mask[2, 3] = 8
source = root / 'dataset/original.fits.fz'
fits.HDUList([fits.PrimaryHDU(), fits.CompImageHDU(signal, header, name='SCI'),
              fits.CompImageHDU(mask, name='BPM')]).writeto(source)
with fits.open(source) as hdus:
    expected = hdus['SCI'].data.astype(np.float64)
expected[mask != 0] = np.nan
header = fits.PrimaryHDU(expected, header).header
staged = root / 'science-input/000000.fits'
fits.PrimaryHDU().writeto(staged)
(staged.parent / 'lco-inputs.json').write_text(json.dumps(dict(version=1, files={
    staged.name: dict(source='dataset/original.fits.fz', bytes=source.stat().st_size,
                      sha256=hashlib.sha256(source.read_bytes()).hexdigest(), header=header.tostring())})))
with native_lco_inputs(root), patch.object(lco_inputs, 'banzai_pixels', wraps=lco_inputs.banzai_pixels) as decode:
    with fits.open(staged, lazy_load_hdus=False) as hdus:
        assert hdus[0].shape == expected.shape and hdus[0].header == header
        assert decode.call_count == 0
        pixels = hdus[0].data
        assert pixels.dtype == np.float64 and pixels.tobytes() == expected.tobytes()
        assert hdus[0].data is pixels and decode.call_count == 1
    with fits.open(staged) as hdus:
        raw = source.read_bytes()
        source.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        try:
            _ = hdus[0].data
        except ValueError as error:
            assert 'integrity check' in str(error)
        else:
            raise AssertionError('Changed original was accepted')
json.dumps(dict(exact_pixels=True, lazy_header=True, changed_source_rejected=True))
`));
  assert.deepEqual(lco, { exact_pixels: true, lazy_header: true, changed_source_rejected: true });
  console.log('Lazy LCO inputs in pinned WASM: PASS', lco);
  console.log(JSON.stringify({ identical_checksums: true, results: result }, null, 2));
} catch (error) {
  console.error(String(error.message).slice(-4000)); process.exitCode = 1;
} finally { await rm(root, { recursive: true, force: true }); }
