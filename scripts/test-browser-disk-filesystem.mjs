import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { loadPyodide } from 'pyodide';
import sqlite3InitModule from '@sqlite.org/sqlite-wasm';
import { DiskStore } from '../services/browser_runner/disk-store.mjs';
import { createDiskFilesystem } from '../services/browser_runner/disk-filesystem.mjs';

const python = await loadPyodide();
const sqlite = await sqlite3InitModule();
const store = new DiskStore(new sqlite.oo1.DB('/filesystem.sqlite', 'c'));
const errors = [];
const fs = python.FS;
fs.mkdir('/disk');
fs.mount(createDiskFilesystem(fs, store, error => errors.push(error)), {}, '/disk');
fs.mkdir('/memory');
fs.writeFile('/browser_storage.py', await readFile('services/browser_runner/browser_storage.py'));
python.runPython("import sys\nsys.path.insert(0, '/')\nfrom browser_storage import install_pyodide_files\nWideFile = install_pyodide_files()");

test('Python file, directory, ZIP, mmap and open-descriptor semantics match MEMFS', () => {
  const source = `
import os, io, zipfile, mmap, hashlib, json
def exercise(root):
    os.makedirs(root + '/a/sub')
    data = bytes(range(256)) * 1025
    path = root + '/a/input.fits'
    with open(path, 'wb') as file: file.write(data)
    with open(path, 'r+b') as file:
        file.seek(65530); file.write(b'changed across block boundary')
        file.truncate(200003)
        file.truncate(300007)
        file.flush()
        with mmap.mmap(file.fileno(), 0) as mapped:
            mapped[19:23] = b'FITS'
            mapped.flush()
    with open(path, 'rb') as file: digest = hashlib.file_digest(file, 'sha256').hexdigest()
    with open(path, 'rb') as old:
        with open(root + '/replacement', 'wb') as new: new.write(b'new')
        os.replace(root + '/replacement', path)
        previous = hashlib.file_digest(old, 'sha256').hexdigest()
    with open(path, 'rb') as old:
        fd = os.dup(old.fileno())
        os.unlink(path)
        old.close()
        with os.fdopen(fd, 'rb') as remaining: unlinked = remaining.read().hex()
    os.symlink('sub', root + '/a/link')
    assert os.path.isdir(root + '/a/link')
    os.unlink(root + '/a/link')
    os.rename(root + '/a/sub', root + '/renamed')
    archive = root + '/archive.zip'
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED, allowZip64=True) as file:
        file.writestr('nested/original.fits', data)
    with zipfile.ZipFile(archive) as file: file.extractall(root + '/extracted')
    with open(root + '/extracted/nested/original.fits', 'rb') as file: extracted = hashlib.file_digest(file, 'sha256').hexdigest()
    return dict(digest=digest, previous=previous, unlinked=unlinked, extracted=extracted,
                listing=sorted(os.listdir(root)), directories=sorted(os.listdir(root + '/a')))
json.dumps([exercise('/memory'), exercise('/disk')], sort_keys=True)
`;
  const [memory, disk] = JSON.parse(python.runPython(source));
  assert.deepEqual(disk, memory);
  assert.equal(errors.length, 0);
});

test('wide-offset transport bypasses the pinned Python FileIO seek limit without changing ZIP decoding', () => {
  const stream = fs.open('/disk/large.fits', 'w+');
  fs.write(stream, Buffer.from('original FITS bytes'), 0, 19, 15 * 1024 ** 3 + 37);
  fs.close(stream);
  const result = JSON.parse(python.runPython(`
with io.BufferedReader(WideFile('/disk/large.fits')) as file:
    file.seek(-24, 2)
    large = dict(size=file.seek(0, 2), tail='')
    file.seek(-24, 2)
    large['tail'] = file.read().hex()
json.dumps(large)
`));
  assert.equal(result.size, 15 * 1024 ** 3 + 37 + 19);
  assert.equal(result.tail, '0000000000' + Buffer.from('original FITS bytes').toString('hex'));
  assert.equal(errors.length, 0);
  const small = fs.readFile('/disk/archive.zip');
  const zip = fs.open('/disk/large.zip', 'w+');
  fs.write(zip, small, 0, small.length, 5 * 1024 ** 3);
  fs.close(zip);
  assert.equal(python.runPython("zipfile.ZipFile('/disk/large.zip').read('nested/original.fits') == bytes(range(256)) * 1025"), true);
});

test('filesystem survives a fresh mount, preserves metadata and never holds file bytes on nodes', () => {
  store.checkpoint();
  fs.unmount('/disk');
  fs.mount(createDiskFilesystem(fs, store, error => errors.push(error)), {}, '/disk');
  assert.equal(python.runPython("open('/disk/extracted/nested/original.fits', 'rb').read(5).hex()"), '0001020304');
  assert.ok(fs.stat('/disk/large.fits').size > 15 * 1024 ** 3);
  const node = fs.lookupPath('/disk/large.fits').node;
  assert.equal(node.contents, undefined);
  store.close();
});

test('a short or failed disk write becomes Python EIO and rolls back without poisoning the interpreter', () => {
  const db = new sqlite.oo1.DB('/fault-filesystem.sqlite', 'c');
  const durable = new DiskStore(db);
  fs.mkdir('/fault');
  const failures = [];
  fs.mount(createDiskFilesystem(fs, durable, error => failures.push(error.message)), {}, '/fault');
  fs.writeFile('/fault/science.fits', new Uint8Array([7, 8, 9]));
  durable.checkpoint();
  const execute = db.exec.bind(db);
  let writes = 0;
  db.exec = function (options) {
    if (typeof options === 'object' && options.sql.startsWith('INSERT INTO blocks') && ++writes === 2) throw new Error('Injected disk write failure');
    return execute(options);
  };
  const result = python.runPython(`
try:
    with open('/fault/science.fits','wb') as file: file.write(b'x' * (128 * 1024))
except OSError as error:
    failed_errno=error.errno
failed_errno
`);
  assert.equal(result, 29);
  assert.equal(python.runPython('3 + 4'), 7);
  assert.equal(durable.failed, true);
  assert.deepEqual(failures, ['Injected disk write failure']);
  durable.close();
  const restored = new DiskStore(new sqlite.oo1.DB('/fault-filesystem.sqlite', 'w'));
  const bytes = new Uint8Array(3);
  restored.read(restored.lookup(1, 'science.fits').id, bytes, 0, 3, 0);
  assert.deepEqual(bytes, new Uint8Array([7, 8, 9]));
  restored.close();
});
